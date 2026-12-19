from decimal import Decimal

from boq.models import BoQ, BoQSection, BoQItem, BoQStatus, BoQClarification


def build_boq_from_engine(
    data,
    project,
    user=None,
    confidence_score=0.0,
    ai_model=None,
    generation_time=None,
    validation_summary=None,
):
    normalized_validation_summary = validation_summary or {}

    if hasattr(validation_summary, "valid"):
        normalized_validation_summary = {
            "valid": validation_summary.valid,
            "errors": list(validation_summary.errors),
            "warnings": list(validation_summary.warnings),
        }

    boq = BoQ.objects.create(
        project=project,
        name="Generated BoQ",
        status=BoQStatus.DRAFT,
        organization=project.organization,
        ai_confidence_score=confidence_score,
        ai_model=ai_model,
        generation_time=generation_time,
        validation_summary=normalized_validation_summary,
    )

    total_amount = Decimal("0")

    for i, section_data in enumerate(data.get("sections", [])):
        section = BoQSection.objects.create(
            boq=boq,
            name=section_data["name"],
            order=i,
            organization=project.organization,
        )

        for item in section_data.get("items", []):
            boq_item = BoQItem.objects.create(
                section=section,
                item_no=item["item_no"],
                description=item["description"],
                unit=item["unit"],
                source_reference=item.get("source_reference"),
                source_evidence_ids=[
                    str(value) for value in item.get("source_evidence_ids", [])
                ],
                quantity_calculation=item.get("quantity_calculation") or "",
                quantity=Decimal(str(item["quantity"])),
                rate=Decimal(str(item["rate"])),
                rate_explanation=item.get("rate_explanation") or {},
                confidence_score=item.get("confidence", 0),
                is_fallback=False,
                rate_source="ai_generated",
                organization=project.organization,
            )
            # BoQItem.save() has already computed ``amount = quantity * rate``.
            total_amount += boq_item.amount

    for clarification in data.get("clarifications", []):
        if isinstance(clarification, str):
            clarification = {"question": clarification}
        if not isinstance(clarification, dict) or not clarification.get("question"):
            continue
        BoQClarification.objects.create(
            boq=boq,
            question=clarification["question"],
            work_scope=clarification.get("work_scope", ""),
            source_reference=clarification.get("source_reference") or "",
            source_evidence=clarification.get("source_evidence", ""),
            source_evidence_ids=[
                str(value) for value in clarification.get("source_evidence_ids", [])
            ],
            organization=project.organization,
        )

    # Keep the denormalised BoQ total in sync with its line items so the
    # pricing-review screen shows the real value instead of the default 0.
    if boq.total_amount != total_amount:
        boq.total_amount = total_amount
        boq.save(update_fields=["total_amount", "updated_at"])

    return boq
