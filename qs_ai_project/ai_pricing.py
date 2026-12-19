# ai_pricing.py
import os
import json
import logging
from datetime import date
from decimal import Decimal, InvalidOperation

import pandas as pd

from qs_ai_project.ai_provider import get_ai_client_and_model

logger = logging.getLogger(__name__)


def get_rate_from_ai(element, description, unit, location="local", *, include_explanation=False):
    """Return an AI-only rate, optionally including a validated build-up."""
    today = date.today().isoformat()
    prompt = f"""
Price one measured BESMM4R BoQ item in Nigerian Naira for {location}, as of {today}.
Price only the described work and supplied unit. Break the rate into direct resource cost components with a plain-language cost basis per BoQ unit, then state direct_subtotal, overheads_and_profit, taxes, and total_rate. The arithmetic must reconcile to two decimal places. Unless the user supplied tax instructions, set taxes to 0 and treat taxes as excluded.

Element: {element}
Full description: {description}
Unit: {unit}

Return only JSON:
{{"currency":"NGN","location":"{location}","pricing_date":"{today}","components":[{{"name":"Materials","amount_per_unit":100,"basis":"AI estimate for materials in one {unit}"}}],"direct_subtotal":100,"overheads_and_profit":15,"taxes":0,"total_rate":115,"confidence":0.5,"assumptions":[],"evidence_note":"Short explanation of the estimate basis"}}

This request provides no live market feed, quotation, or external source. Do not invent named publications, suppliers, URLs, dates, quotations, or source claims. Return no external_sources field. Label this as an AI market estimate and list material assumptions. Do not use a rate library, template, cached value, or fallback.
"""

    client, model = get_ai_client_and_model()
    if client is None:
        raise RuntimeError(
            "No API key configured for the selected AI provider; "
            "AI pricing cannot continue."
        )

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": "You are a careful Nigerian quantity surveyor. Explain the unit rate with an arithmetic cost build-up and do not claim external evidence you were not given.",
                },
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=4096,
            temperature=0.1,
        )
        content = response.choices[0].message.content or ""
    except Exception:
        logger.exception("AI unit-rate request failed")
        raise

    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"AI returned invalid rate explanation JSON: {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("components"), list) or not data["components"]:
        raise ValueError("AI rate explanation must contain direct cost components.")
    if "external_sources" in data and data["external_sources"]:
        raise ValueError("AI claimed external pricing sources that were not supplied.")

    try:
        component_total = Decimal("0")
        components = []
        for component in data["components"]:
            if not isinstance(component, dict):
                raise ValueError("Each rate component must be an object.")
            amount = Decimal(str(component["amount_per_unit"]))
            if not amount.is_finite() or amount < 0:
                raise ValueError("Component costs must be finite and non-negative.")
            component_total += amount
            components.append(
                {
                    "name": str(component["name"]).strip(),
                    "amount_per_unit": str(amount.quantize(Decimal("0.01"))),
                    "basis": str(component["basis"]).strip(),
                }
            )
        direct_subtotal = Decimal(str(data["direct_subtotal"]))
        overheads = Decimal(str(data["overheads_and_profit"]))
        taxes = Decimal(str(data["taxes"]))
        total_rate = Decimal(str(data["total_rate"]))
        confidence = float(data["confidence"])
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError(f"AI returned an incomplete rate build-up: {exc}") from exc

    money = Decimal("0.01")
    if component_total.quantize(money) != direct_subtotal.quantize(money):
        raise ValueError("AI rate component amounts do not equal direct_subtotal.")
    if (direct_subtotal + overheads + taxes).quantize(money) != total_rate.quantize(money):
        raise ValueError("AI rate build-up does not reconcile to total_rate.")
    if total_rate <= 0 or overheads < 0 or taxes < 0:
        raise ValueError("AI returned a non-positive rate or negative additions.")
    if not 0 <= confidence <= 1:
        raise ValueError("AI rate confidence must be between 0 and 1.")

    explanation = {
        "currency": "NGN",
        "location": str(location),
        "pricing_date": today,
        "components": components,
        "direct_subtotal": str(direct_subtotal.quantize(money)),
        "overheads_and_profit": str(overheads.quantize(money)),
        "taxes": str(taxes.quantize(money)),
        "total_rate": str(total_rate.quantize(money)),
        "confidence": confidence,
        "assumptions": [str(value) for value in data.get("assumptions", [])],
        "evidence_note": (
            "AI market estimate based on the item description and model cost knowledge. "
            "No live quotation or external market source was supplied. "
            + str(data.get("evidence_note") or "")
        ).strip(),
        "external_sources": [],
    }
    return explanation if include_explanation else float(total_rate)


# Cache to avoid reloading repeatedly
_RATE_LIBRARY = None
_RATE_LOCATION = None

def _load_rate_library(location="local"):
    """
    Load rate_library_<location>.csv if available,
    otherwise fallback to rate_library.csv.
    """
    global _RATE_LIBRARY, _RATE_LOCATION

    if _RATE_LOCATION == location and _RATE_LIBRARY is not None:
        return  # Already loaded

    base_path = os.path.dirname(os.path.abspath(__file__))
    loc_file = os.path.join(base_path, f"rate_library_{location.lower()}.csv")
    default_file = os.path.join(base_path, "rate_library.csv")

    csv_path = loc_file if os.path.exists(loc_file) else default_file

    if not os.path.exists(csv_path):
        print(f"⚠️ No rate library found for {location}. Expected: {csv_path}")
        _RATE_LIBRARY = pd.DataFrame(columns=["Element", "Unit", "BaseRate"])
        _RATE_LOCATION = location
        return

    try:
        _RATE_LIBRARY = pd.read_csv(csv_path, comment="#").dropna(subset=["Element"])
        _RATE_LIBRARY["Element"] = _RATE_LIBRARY["Element"].str.strip().str.lower()
        _RATE_LIBRARY["Unit"] = _RATE_LIBRARY["Unit"].str.strip().str.lower()
        _RATE_LOCATION = location
        print(f"✅ Loaded rate library for {location}: {os.path.basename(csv_path)}")
    except Exception as e:
        print(f"⚠️ Error loading {csv_path}: {e}")
        _RATE_LIBRARY = pd.DataFrame(columns=["Element", "Unit", "BaseRate"])
        _RATE_LOCATION = location


def get_rate_from_library(element, description="", unit="", location="local"):
    """
    Look up a unit rate from the rate library (location-specific if available).
    """
    global _RATE_LIBRARY
    _load_rate_library(location)

    if _RATE_LIBRARY is None or _RATE_LIBRARY.empty:
        return None

    element_key = (element or "").strip().lower()
    unit_key = (unit or "").strip().lower()

    # Try exact element + unit match
    match = _RATE_LIBRARY[
        (_RATE_LIBRARY["Element"] == element_key) &
        (_RATE_LIBRARY["Unit"] == unit_key)
    ]

    # Fallback: element-only match
    if match.empty:
        match = _RATE_LIBRARY[_RATE_LIBRARY["Element"] == element_key]

    if not match.empty:
        try:
            return float(match.iloc[0]["BaseRate"])
        except ValueError:
            return None

    # Fuzzy fallback
    for _, row in _RATE_LIBRARY.iterrows():
        if element_key in str(row["Element"]):
            try:
                return float(row["BaseRate"])
            except (TypeError, ValueError, KeyError):
                continue

    return None


if __name__ == "__main__":
    print("🔍 Testing multi-location rate lookup...\n")
    print("Kaduna - Blockwork (m²):", get_rate_from_library("Blockwork", unit="m²", location="Kaduna"))
    print("Abuja  - Painting (m²):", get_rate_from_library("Painting", unit="m²", location="Abuja"))
    print("Lagos  - Doors (No.):", get_rate_from_library("Doors", unit="No.", location="Lagos"))






