# boq/services/ai_generator.py

import json
import logging

from django.conf import settings

from qs_ai_project.ai_provider import get_ai_client_and_model

logger = logging.getLogger(__name__)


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

        logger.info("Generating BoQ with AI model %s", self.model)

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
- Price every item using your construction cost knowledge for Nigeria.
- Do not use or claim any template, default, CSV, rate-library, or fallback values.
- Do not include fields other than those in the schema.

EXTRACTION RULES:
- Extract REAL quantities and rates from the document text. Do NOT use zeros.
- If a quantity is not explicitly stated, estimate it from dimensions shown in the document.
- If a rate is not available, use your construction cost knowledge to provide a realistic Nigerian market rate in Naira.
- The quantity must be greater than 0 for every item.
- Use standard construction units like "sq m", "sq ft", "m", "m3", "kg", "item", "no", "lm".
- Confidence should reflect how certain you are about the extracted values (0.0 to 1.0).
"""

        try:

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
                # Groq's default completion budget can truncate a larger BoQ
                # while still returning HTTP 200. JSON mode also prevents
                # markdown or explanatory text around the payload.
                response_format={"type": "json_object"},
                max_completion_tokens=8192,
            )

            content = response.choices[0].message.content
            finish_reason = response.choices[0].finish_reason
        except Exception as exc:
            logger.exception("AI BoQ generation failed")
            raise RuntimeError(f"AI BoQ generation failed: {exc}") from exc

        if not content:
            raise ValueError("AI returned an empty BoQ response.")

        if finish_reason == "length":
            raise ValueError(
                "AI BoQ response was truncated at the completion token limit. "
                "Reduce the source document size or increase the configured "
                "completion budget."
            )

        try:
            data = json.loads(content)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"AI returned invalid BoQ JSON: {exc}") from exc

        if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
            raise ValueError("AI response must contain a sections list.")

        # These are internal legacy metadata fields, not AI pricing inputs.
        # Ignore model-generated claims about whether values came from a
        # fallback; rates and quantities must come from the AI response itself.
        for section in data["sections"]:
            if not isinstance(section, dict):
                continue
            for item in section.get("items", []):
                if isinstance(item, dict):
                    item.pop("is_fallback", None)
                    item.pop("rate_source", None)

        return data
