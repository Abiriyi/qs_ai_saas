# boq/services/ai_generator.py

import json
import logging
from datetime import date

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

        pricing_date = date.today().isoformat()

        SYSTEM_PROMPT = f"""
You are an expert Quantity Surveyor working in Nigeria.

Your task is to take off and price a detailed Bill of Quantities from the supplied construction documents. Follow the Nigerian Institute of Quantity Surveyors' BESMM 4th Edition Revised (BESMM4R) as the measurement and description basis.

Return ONLY valid JSON.
Do not include markdown.
Do not include explanations.
Do not wrap the JSON in code fences.

The JSON MUST follow exactly this schema:

{{
    "sections":[
        {{
            "name":"BESMM4R section/work package name and code where verified",
            "items":[
                {{
                    "item_no":"A.1",
                    "description":"Mobilization and demobilization of plant and equipment",
                    "unit":"item",
                    "source_reference":"Drawing A-101, page 2",
                    "source_evidence_ids":[],
                    "quantity_calculation":"1",
                    "quantity":1,
                    "rate":500000,
                    "rate_explanation":{"currency":"NGN","location":"Nigeria (location not specified)","pricing_date":"{pricing_date}","components":[{"name":"Labour","amount_per_unit":400000,"basis":"AI-estimated labour for this item"}],"direct_subtotal":400000,"overheads_and_profit":100000,"taxes":0,"total_rate":500000,"confidence":0.55,"assumptions":[],"evidence_note":"AI market estimate; no external quotation or source document supplied.","external_sources":[]},
                    "confidence":0.8
                }}
            ]
        }}
    ],
    "clarifications":[{"question":"Confirm foundation trench depth","work_scope":"Foundation excavation","source_reference":"Drawing S-101, page 3","source_evidence":"Visible note: foundation trench width 600 mm; depth is not stated."}]
}}

MEASUREMENT AND COMPLETENESS WORKFLOW:
1. Review all supplied text before taking off quantities. Build an internal scope checklist covering every work element actually shown or specified: preliminaries; demolition/alterations where applicable; substructure; concrete, reinforcement and formwork; masonry; structural steel/timber; finishes; doors/windows/glazing; roofing; plumbing, drainage and sanitary installations; electrical and other building services; external works. Do not add an element just because it appears on this checklist.
2. Measure each supported element from explicit dimensions, dimension strings, schedules, counts, or stated quantities in the source. Show the complete dimensions and arithmetic in the quantity field's supporting internal calculation before returning the final quantity. Apply BESMM4R rules for item separation, units, deductions, laps, waste, and description; do not add waste unless the method/specification requires it.
3. Cross-check totals and duplicates (e.g. opening counts against schedules, floor areas against room dimensions, wall areas against perimeter/height less openings, concrete volumes against member dimensions). Never count the same work twice across drawings, schedules, and specifications.
   Visual extraction regions overlap intentionally; repeated dimension strings or schedule rows from adjacent regions on the same page are one source observation, not additional work.
4. If a dimension, specification, or scope boundary needed for measurement is absent or unreadable, do not guess, use typical dimensions, assume a rectangular shape, or invent a quantity. Put the affected work and the exact missing information in `clarifications`; omit only that unmeasurable line. Do not use a token quantity such as 1 to evade this rule.
5. Cover all measurable work shown in the documents, with separate lines where the measurement rules or materially different material/specification/size require separate items. Do not collapse a whole trade to one generic item. Do not create work that the documents do not show or specify.

ITEM RULES:
- Organize by the applicable BESMM4R work sections and sub-sections, not by rooms. Use section codes only when you know them; never invent a BESMM code. Keep a consistent, unique item numbering sequence within the BoQ.
- Write full, tender-ready descriptions: work/material, type or grade, dimensions/thickness, location/level where relevant, method/finish, and other distinguishing particulars that are stated or measurable. State an unknown specification in `clarifications`; never invent it.
- Set `source_reference` to the drawing/document number and page supporting the item whenever that information is available. Do not invent drawing numbers or page references; otherwise use null.
- Set `source_evidence_ids` to the IDs of the retained drawing regions that support the item. Use only IDs present in the visual extraction evidence; use an empty list when no drawing crop applies.
- Set `quantity_calculation` to a numeric arithmetic expression that exactly produces the quantity in the stated unit. Use only numbers, parentheses, +, -, *, and /. Put units and dimension labels in the description, not inside the expression. Show deductions as subtraction. Never use an unexplained stated total as a formula; if the take-off cannot be expressed from supported dimensions/counts, omit that line and add a clarification.
- Use room names only as a location qualifier where useful, never as the work description.
- Use BESMM4R units and conventions. Keep units consistent (m, m2, m3, kg, nr, item, or the applicable standard unit); do not mix `sq m`, `m2`, and `m²` in one BoQ.
- Price each measured item in Nigerian Naira using AI market knowledge for the project's stated location and current date. Treat each rate as an estimate, not a quotation. Do not use or claim any template, default, CSV, rate-library, cached, or fallback value.
- Include a `rate_explanation` for every item. Break the unit rate into direct cost components (`name`, `amount_per_unit`, `basis`), `direct_subtotal`, `overheads_and_profit`, `taxes`, and `total_rate`; these must add up exactly to the item `rate` to two decimal places. Include `currency`=`NGN`, `location`, current `pricing_date` (YYYY-MM-DD), `confidence` (0 to 1), `assumptions`, `evidence_note`, and `external_sources`.
- Be explicit that rates are AI market estimates. No live quotation/database is supplied in this generation call: set `external_sources` to an empty list and do not invent source names, URLs, quotations, or supplier evidence. State assumptions and exclusions in plain language.
- Do not include fields other than `sections` and `clarifications`, or the fields defined on each item in the schema.

QUANTITY AND RATE RULES:
- Every quantity must be traceable to source dimensions/counts and BESMM4R measurement logic. Derive quantities from dimensions shown in the documents; do not estimate missing dimensions. Quantities must be greater than zero.
- Every rate must be AI-generated for the stated location and specification. A missing/invalid AI price is an error to report; never silently substitute a library or default.
- Confidence reflects evidence quality and calculation certainty, not how plausible a guess sounds (0.0 to 1.0).
- `clarifications` must always be present, as an empty list when nothing is missing. Be specific enough that a designer can resolve each entry.
- For each clarification, include only the directly relevant visible source facts in `source_evidence` so a later targeted resolution does not need to regenerate unrelated BoQ items. Do not duplicate the entire drawing or document.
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
                max_completion_tokens=16384,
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

    def resolve_clarification(
        self,
        *,
        question,
        work_scope,
        source_reference,
        source_evidence,
        source_evidence_ids,
        response,
        existing_item_numbers,
    ):
        """Generate only the BoQ lines supported by one answered clarification."""
        system_prompt = """You are a Nigerian Quantity Surveyor resolving one BoQ measurement clarification under BESMM4R.
Use only the clarification question, scope, source reference, relevant source evidence, and QS response supplied below. Do not revise or add unrelated work. Do not invent dimensions, specifications, or quantities. If the answer still lacks information needed to measure, return no item for that work and ask a precise follow-up question.

Return only JSON in this shape:
{"items":[{"section_name":"BESMM4R work section","item_no":"unique item number","description":"full tender-ready description","unit":"BESMM4R unit","source_reference":"source document/page or null","source_evidence_ids":[],"quantity_calculation":"numeric expression using only numbers and + - * / parentheses","quantity":1,"rate":1,"rate_explanation":{"currency":"NGN","location":"...","pricing_date":"YYYY-MM-DD","components":[{"name":"Materials","amount_per_unit":1,"basis":"..."}],"direct_subtotal":1,"overheads_and_profit":0,"taxes":0,"total_rate":1,"confidence":0.5,"assumptions":[],"evidence_note":"AI market estimate; no external source supplied.","external_sources":[]},"confidence":0.8}],"follow_up_questions":[]}
The arithmetic expression must evaluate exactly to quantity when rounded to 3 decimal places. Rate explanation component amounts, overhead and profit, and taxes must sum to `rate` to two decimal places. Rates are AI-generated Nigerian Naira estimates. Do not fabricate sources, supplier quotes, or live market data. Each item must be supported by the supplied answer. `source_evidence_ids` may contain only IDs in the supplied source_evidence_ids list. Do not use libraries, cached rates, defaults, or fallback values. Use no fields other than those shown.
"""
        user_prompt = json.dumps(
            {
                "clarification_question": question,
                "work_scope": work_scope,
                "source_reference": source_reference,
                "source_evidence": source_evidence,
                "source_evidence_ids": source_evidence_ids,
                "source_evidence_ids": source_evidence_ids,
                "quantity_surveyor_response": response,
                "existing_item_numbers_to_avoid": existing_item_numbers,
            },
            ensure_ascii=False,
        )
        try:
            completion = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={"type": "json_object"},
                max_completion_tokens=8192,
                temperature=0,
            )
        except Exception as exc:
            logger.exception("AI clarification resolution failed")
            raise RuntimeError(f"AI clarification resolution failed: {exc}") from exc

        content = completion.choices[0].message.content
        if not content:
            raise ValueError("AI returned an empty clarification resolution.")
        if completion.choices[0].finish_reason == "length":
            raise ValueError("AI clarification resolution was truncated.")
        try:
            data = json.loads(content)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"AI returned invalid clarification JSON: {exc}") from exc
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("items"), list)
            or not isinstance(data.get("follow_up_questions", []), list)
        ):
            raise ValueError(
                "AI clarification resolution must contain items and follow_up_questions lists."
            )
        return data
