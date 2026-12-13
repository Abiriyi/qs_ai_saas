# ai_pricing.py
import os
import re
import logging

import pandas as pd

from qs_ai_project.ai_provider import get_ai_client_and_model

logger = logging.getLogger(__name__)


def get_rate_from_ai(element, description, unit, location="local"):
    """
    Query the configured AI provider for a unit rate. Fail rather than using
    a local rate library when AI pricing is unavailable.
    """
    prompt = f"""
    You are a professional Quantity Surveyor familiar with {location} construction market rates.
    Provide a realistic unit rate for the following BoQ item:
    Element: {element}
    Description: {description}
    Unit: {unit}
    Output ONLY the number without currency symbol or extra text.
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
                {"role": "system", "content": "You are a helpful QS assistant providing accurate construction unit rates."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.2
        )
        rate_str = (response.choices[0].message.content or "").strip()
    except Exception:
        logger.exception("AI unit-rate request failed")
        raise

    match = re.fullmatch(
        r"(?:₦\s*)?(\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?",
        rate_str,
    )
    if not match:
        raise ValueError(f"AI returned an invalid unit rate: {rate_str!r}")

    rate = float(rate_str.replace("₦", "").replace(",", "").strip())
    if rate <= 0:
        raise ValueError(f"AI returned a non-positive unit rate: {rate_str!r}")
    return rate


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






