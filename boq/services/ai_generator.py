# boq/services/ai_generator.py

import json
import logging

from django.conf import settings

from qs_ai_project.context_loader import (
    get_default_boq_items,
    get_default_confidence,
    get_currency_symbol,
    get_currency_code,
    get_default_locations,
    get_default_location,
    get_rate_from_library_with_fallback,
)

from qs_ai_project.ai_provider import get_ai_client_and_model

logger = logging.getLogger(__name__)


def _build_default_lookup(default_items):
    """Build a lookup dict keyed by item_no from default boq items."""
    lookup = {}
    for section in default_items:
        for item in section.get("items", []):
            lookup[item["item_no"]] = item
    return lookup


def _iter_context_items(node, context=()):
    """Yield YAML line items together with their work-section descriptions."""
    if isinstance(node, list):
        for child in node:
            yield from _iter_context_items(child, context)
        return

    if not isinstance(node, dict):
        return

    label = node.get("name") or node.get("text")
    item_context = context
    if label:
        label = str(label).strip()
        if label and (not context or context[-1] != label):
            item_context = (*context, label)

    if "item_no" in node:
        yield node, item_context
        return

    for key in ("work_sections", "preambles", "sub_preambles", "items"):
        yield from _iter_context_items(node.get(key, []), item_context)


def _apply_defaults(data, default_lookup):
    """
    Replace any AI-generated items with quantity <= 0 or rate <= 0
    with values from the default measurement context.

    Items that receive any defaulted value are flagged ``is_fallback``
    so a QS knows to review and replace them with document-extracted values.
    """
    if not default_lookup:
        return data

    for section in data.get("sections", []):
        for item in section.get("items", []):
            item_no = item.get("item_no", "")
            default_item = default_lookup.get(item_no)

            if default_item is None:
                continue

            item_received_default = False

            # Fix quantity if zero or missing
            try:
                qty = float(item.get("quantity", 0) or 0)
            except (TypeError, ValueError):
                qty = 0
            if qty <= 0:
                default_qty = float(default_item.get("quantity", 0) or 0)
                item["quantity"] = default_qty if default_qty > 0 else 1.0
                item_received_default = True
                logger.info(
                    f"Fallback: item {item_no} quantity set to default {item['quantity']}"
                )

            # Fix rate if zero or missing - try rate library first, then YAML default
            try:
                rate = float(item.get("rate", 0) or 0)
            except (TypeError, ValueError):
                rate = 0
            if rate <= 0:
                item_received_default = True
                # Try rate library with element from item number prefix
                element_prefix = item_no.split(".")[0] if item_no else ""
                location = get_default_location()
                lib_rate = get_rate_from_library_with_fallback(
                    element=element_prefix,
                    unit=item.get("unit", ""),
                    location=location,
                    description=item.get("description", ""),
                )
                if lib_rate is not None and lib_rate > 0:
                    item["rate"] = lib_rate
                    item["rate_source"] = "rate_library_csv"
                    logger.info(
                        f"Fallback: item {item_no} rate set from library to ₦{item['rate']:,.2f}"
                    )
                else:
                    item["rate"] = default_item.get("rate", 0)
                    item["rate_source"] = "measurement_context_yaml"
                    logger.info(
                        f"Fallback: item {item_no} rate set to YAML default ₦{item['rate']:,.2f}"
                    )

            # Fix description if empty or looks like a room name
            desc = (item.get("description") or "").strip()
            room_keywords = ["living room", "kitchen", "bedroom", "bathroom",
                             "dining", "passage", "foyer", "store", "entrance"]
            if not desc or any(rk in desc.lower() for rk in room_keywords):
                item["description"] = default_item.get("description", item.get("description", ""))
                item_received_default = True
                logger.info(
                    f"Fallback: item {item_no} description set to default"
                )

            # Fix confidence if zero or missing
            try:
                conf = float(item.get("confidence", 0) or 0)
            except (TypeError, ValueError):
                conf = 0
            if conf <= 0:
                item["confidence"] = default_item.get(
                    "confidence", get_default_confidence()
                )
                item_received_default = True

            # Flag any item that received a defaulted value as fallback.
            if item_received_default:
                item["is_fallback"] = True

    return data


class BoQAIGenerator:

    def __init__(self):
        provider = str(getattr(settings, "AI_PROVIDER", "openai")).strip().lower()
        self.client, self.model = get_ai_client_and_model()
        if self.client is None:
            if provider == "groq":
                raise RuntimeError(
                    "AI_PROVIDER is 'groq' but GROQ_API_KEY is not set. "
                    "Get a key at https://console.groq.com/ or set "
                    "AI_PROVIDER=openai."
                )
            raise RuntimeError(
                "OPENAI_API_KEY is not set. Set AI_PROVIDER=groq with a "
                "Groq key, or provide OPENAI_API_KEY."
            )

        # Load default measurement context for fallback
        self.default_lookup = _build_default_lookup(get_default_boq_items())
        self.currency_symbol = get_currency_symbol()
        self.currency_code = get_currency_code()
        self.default_locations = get_default_locations()
        self.default_location = get_default_location()
        if self.default_lookup:
            logger.info(
                f"Loaded {len(self.default_lookup)} default BoQ items for fallback"
            )
        logger.info(
            f"Currency: {self.currency_symbol} ({self.currency_code}), "
            f"Default location: {self.default_location}"
        )

    def generate(self, text: str):

        SYSTEM_PROMPT = f"""
You are an expert Quantity Surveyor working in Nigeria.

Your task is to convert construction documents into a structured Bill of Quantities (BoQ) organized by TRADE SECTIONS, not by rooms.

Return ONLY valid JSON.
Do not include markdown.
Do not include explanations.
Do not wrap the JSON in code fences.

The JSON MUST follow exactly this schema:

{{
    "sections":[
        {{
            "name":"A. Preliminaries",
            "items":[
                {{
                    "item_no":"A.1",
                    "description":"Mobilization and demobilization of plant and equipment",
                    "unit":"item",
                    "quantity":1,
                    "rate":500000,
                    "confidence":0.8
                }}
            ]
        }}
    ]
}}

TRADE SECTIONS (use these section names, organized by trade):
- A. Preliminaries (mobilization, site setup, scaffolding, insurance)
- B. Excavation & Earthworks (trench excavation, backfilling, disposal, compaction)
- C. Concrete Works (blinding, structural concrete, formwork, reinforcement)
- D. Masonry Works (blockwork, plastering, rendering, pointing)
- E. Roofing Works (roof structure, roofing sheets/tiles, gutters, downpipes)
- F. Flooring Works (floor screed, floor tiles, skirting)
- G. Joinery Works (doors, windows, cabinets, wardrobes)
- H. Plumbing & Drainage (water supply, drainage, sanitary ware, septic tank)
- I. Electrical Works (wiring, switches, sockets, lighting, distribution board)
- J. Painting & Decorating (undercoat, gloss, emulsion, exterior paint)
- K. External Works (paving, fencing, landscaping, driveway)

ITEM RULES:
- Group items under the appropriate TRADE SECTION, not by room name
- Each section should have a letter prefix (A, B, C, etc.) followed by a period
- Item numbers should follow the format: SectionLetter.ItemNumber (e.g., C.1, C.2, C.3)
- Description should describe the WORK TRADE with materials specification (e.g., "Excavation for foundation trenches (footings), average depth 1.0m, width 0.69m", "Concrete blinding 50mm thick under floor slab, mix ratio 1:3:6 cement:sand:stones")
- Do NOT use room names as descriptions (e.g., do NOT write "Living Room" or "Kitchen")
- Instead write trade descriptions with specifications (e.g., "Floor screeding 50mm thick - Living Room", "Wall tiles 400x400mm - Kitchen", "Concrete strip footing 450x300mm, mix 1:2:4")
- Include material specifications where relevant: concrete mix ratios, excavation depth, blockwork thickness, plastering coats, paint coats, etc.
- All rates must be in Nigerian Naira (₦). Use realistic Nigerian market rates.
- Default locations: Kaduna, Abuja, Kano, Lagos, Port-Harcourt

EXTRACTION RULES:
- Extract REAL quantities and rates from the document text. Do NOT use zeros.
- If a quantity is not explicitly stated, estimate it from dimensions shown in the document.
- If a rate is not available, use your construction cost knowledge to provide a realistic Nigerian market rate in Naira.
- The quantity must be greater than 0 for every item.
- Use standard construction units like "sq m", "sq ft", "m", "m3", "kg", "item", "no", "lm".
- Confidence should reflect how certain you are about the extracted values (0.0 to 1.0).
"""

        try:

            # Use chat.completions (supported by both OpenAI and Groq).
            # Groq does not support the newer /responses endpoint.
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "system",
                        "content": SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": text,
                    },
                ],
            )

            content = response.choices[0].message.content
            logger.info("AI response:")
            logger.info(content)

        except Exception as exc:

            # AI completely failed (rate limit, API error, network, etc.).
            # Fall back to a template BoQ built from measurement_context.yaml
            # with rates from rate_library.csv so the user is not left with
            # a failed document.
            logger.warning(
                "AI generation failed: %s. Falling back to template BoQ.",
                exc,
            )
            return self._build_fallback_boq(str(exc))

        try:

            data = json.loads(content)

        except json.JSONDecodeError as exc:

            # AI returned invalid JSON — fall back to template BoQ rather than
            # failing the whole document.
            logger.warning(
                "AI returned invalid JSON: %s. Falling back to template BoQ.",
                exc,
            )
            return self._build_fallback_boq("AI returned invalid JSON")

        if "sections" not in data:

            logger.warning(
                "AI response missing 'sections'. Falling back to template BoQ."
            )
            return self._build_fallback_boq("AI response missing 'sections'")

        # Apply fallback defaults for any items with zero/missing values
        data = _apply_defaults(data, self.default_lookup)
        data["_generation_method"] = "ai"

        return data

    def _build_fallback_boq(self, reason: str) -> dict:
        """
        Build a fallback BoQ from measurement_context.yaml default items when
        AI generation completely fails. Rates are resolved from rate_library.csv
        (via get_rate_from_library_with_fallback) with YAML defaults as last
        resort. All items are marked as fallback with low confidence so a QS
        knows to review and replace them with document-extracted values.

        Returns a dict in the same shape as AI output plus a
        ``_generation_method`` / ``_fallback_reason`` marker.
        """
        data: dict = {
            "sections": [],
            "_generation_method": "fallback_template",
            "_fallback_reason": reason,
        }

        for section_data in get_default_boq_items():
            section_items = []
            section_code = str(section_data.get("section", "")).split(".", 1)[0].strip()

            for item_index, (item_data, item_context) in enumerate(
                _iter_context_items(section_data),
                start=1,
            ):
                # The source's single-letter item labels repeat in different
                # work sections. Use a stable section sequence for unique BoQ
                # item numbers and keep the full hierarchy in the description.
                item_no = f"{section_code}.{item_index}"
                unit = item_data.get("unit") or "item"
                description_parts = [
                    *item_context,
                    str(item_data.get("description", "")).strip(),
                ]
                description = " — ".join(
                    part for part in description_parts if part
                )
                element = item_context[0] if item_context else section_code

                # Resolve rate: rate_library.csv first, then YAML default.
                lib_rate = get_rate_from_library_with_fallback(
                    element=element,
                    unit=unit,
                    location=self.default_location,
                    description=description,
                )
                if lib_rate is not None and lib_rate > 0:
                    rate = float(lib_rate)
                    rate_source = "rate_library_csv"
                else:
                    rate = float(item_data.get("rate", 0) or 0)
                    rate_source = "measurement_context_yaml"

                quantity = float(item_data.get("quantity", 0) or 0)
                if quantity <= 0:
                    quantity = 1.0  # Fallback items need a nonzero quantity.

                section_items.append(
                    {
                        "item_no": item_no,
                        "description": description,
                        "unit": unit,
                        "quantity": quantity,
                        "rate": rate,
                        "confidence": 0.3,  # Low confidence — template, not extracted.
                        "is_fallback": True,
                        "rate_source": rate_source,
                    }
                )

            data["sections"].append(
                {
                    "name": section_data.get("section", "Unknown"),
                    "items": section_items,
                }
            )

        logger.info(
            "Built fallback BoQ with %d section(s) from measurement_context.yaml (reason: %s)",
            len(data["sections"]),
            reason,
        )
        return data
