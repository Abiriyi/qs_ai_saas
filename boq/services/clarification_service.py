"""Resolve an answered BoQ clarification into only the affected AI BoQ lines."""

from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from boq.models import (
    BoQClarification,
    BoQItem,
    BoQItemReviewStatus,
    BoQSection,
    BoQStatus,
)
from boq.services.ai_generator import BoQAIGenerator
from boq.services.quantity_calculation import (
    QuantityCalculationError,
    evaluate_quantity_calculation,
)
from boq.services.validators.schemas import BoQItemSchema
from boq.services.validators.rate_build_up import validate_rate_build_up


class ClarificationResolutionError(ValueError):
    pass


class BoQClarificationService:
    @staticmethod
    def _sync_validation_summary(boq):
        summary = dict(boq.validation_summary or {})
        pending = BoQClarification.objects.filter(boq=boq).exclude(
            status=BoQClarification.Status.RESOLVED
        )
        summary["clarifications"] = [
            {
                "question": record.question,
                "work_scope": record.work_scope,
                "source_reference": record.source_reference or None,
            }
            for record in pending
        ]
        boq.validation_summary = summary
        boq.save(update_fields=["validation_summary", "updated_at"])

    @classmethod
    def resolve(cls, clarification_id):
        clarification = (
            BoQClarification.objects.select_related("boq", "answered_by")
            .get(pk=clarification_id)
        )
        if clarification.status == BoQClarification.Status.RESOLVED:
            return {"status": clarification.status, "items": clarification.resolution_item_ids}
        if not clarification.response.strip():
            raise ClarificationResolutionError("Enter a QS response before resolving this clarification.")

        boq = clarification.boq
        if boq.is_frozen or boq.status not in {BoQStatus.DRAFT, BoQStatus.REVIEW_PENDING}:
            raise ClarificationResolutionError(
                "This BoQ is approved, sealed, or otherwise locked. Create a new BoQ revision before adding items."
            )

        existing_item_numbers = list(
            BoQItem.objects.filter(section__boq=boq).values_list("item_no", flat=True)
        )
        ai = BoQAIGenerator()
        response = ai.resolve_clarification(
            question=clarification.question,
            work_scope=clarification.work_scope,
            source_reference=clarification.source_reference,
            source_evidence=clarification.source_evidence,
            source_evidence_ids=clarification.source_evidence_ids,
            response=clarification.response,
            existing_item_numbers=existing_item_numbers,
        )

        follow_up_questions = response.get("follow_up_questions", [])
        if any(not isinstance(question, str) or not question.strip() for question in follow_up_questions):
            raise ClarificationResolutionError("AI returned an invalid follow-up clarification.")

        proposed_items = response["items"]
        if not proposed_items and not follow_up_questions:
            raise ClarificationResolutionError(
                "AI did not produce an item or a follow-up question for this clarification."
            )
        if not isinstance(proposed_items, list):
            raise ClarificationResolutionError("AI returned an invalid item list.")

        validated_items = []
        item_numbers = set(existing_item_numbers)
        for proposed in proposed_items:
            if not isinstance(proposed, dict):
                raise ClarificationResolutionError("AI returned a malformed item.")
            section_name = str(proposed.pop("section_name", "")).strip()
            if not section_name:
                raise ClarificationResolutionError("AI item is missing its BESMM work section.")
            try:
                item = BoQItemSchema.model_validate(proposed)
            except Exception as exc:
                raise ClarificationResolutionError(f"AI item failed validation: {exc}") from exc
            if item.item_no in item_numbers:
                raise ClarificationResolutionError(
                    f'AI returned duplicate item number "{item.item_no}".'
                )
            item_numbers.add(item.item_no)
            allowed_evidence_ids = set(clarification.source_evidence_ids or [])
            if not {str(value) for value in item.source_evidence_ids}.issubset(allowed_evidence_ids):
                raise ClarificationResolutionError(
                    f'AI item "{item.item_no}" references drawing evidence outside this clarification.'
                )
            if not item.quantity_calculation:
                raise ClarificationResolutionError(
                    f'AI item "{item.item_no}" has no quantity calculation.'
                )
            try:
                calculated = evaluate_quantity_calculation(
                    item.quantity_calculation
                ).quantize(Decimal("0.001"))
            except QuantityCalculationError as exc:
                raise ClarificationResolutionError(
                    f'AI item "{item.item_no}" has invalid arithmetic: {exc}'
                ) from exc
            reported = Decimal(str(item.quantity)).quantize(Decimal("0.001"))
            if calculated != reported:
                raise ClarificationResolutionError(
                    f'AI item "{item.item_no}" quantity {reported} does not match '
                    f"its calculation ({calculated})."
                )
            try:
                validate_rate_build_up(item.rate_explanation, item.rate)
            except (KeyError, TypeError, ValueError) as exc:
                raise ClarificationResolutionError(
                    f'AI item "{item.item_no}" has an invalid rate build-up: {exc}'
                ) from exc
            validated_items.append((section_name, item))

        created_items = []
        with transaction.atomic():
            if validated_items:
                max_order = (
                    BoQSection.objects.filter(boq=boq)
                    .order_by("-order")
                    .values_list("order", flat=True)
                    .first()
                )
                next_order = (max_order or 0) + 1
                sections = {
                    section.name.strip().casefold(): section
                    for section in BoQSection.objects.filter(boq=boq)
                }
                for section_name, item_data in validated_items:
                    key = section_name.casefold()
                    section = sections.get(key)
                    if section is None:
                        section = BoQSection.objects.create(
                            boq=boq,
                            name=section_name,
                            order=next_order,
                            organization=boq.organization,
                        )
                        sections[key] = section
                        next_order += 1

                    item_timestamp = timezone.now()
                    item_review_status = (
                        BoQItemReviewStatus.PENDING_REVIEW
                        if boq.status == BoQStatus.REVIEW_PENDING
                        else BoQItemReviewStatus.DRAFT
                    )
                    new_item = BoQItem.objects.create(
                        section=section,
                        item_no=item_data.item_no,
                        description=item_data.description,
                        unit=item_data.unit,
                        quantity=Decimal(str(item_data.quantity)),
                        quantity_calculation=item_data.quantity_calculation,
                        rate=Decimal(str(item_data.rate)),
                        rate_explanation=item_data.rate_explanation or {},
                        confidence_score=item_data.confidence,
                        source_reference=item_data.source_reference or clarification.source_reference,
                        source_evidence_ids=(
                            [str(value) for value in item_data.source_evidence_ids]
                            or clarification.source_evidence_ids
                        ),
                        rate_source="ai_generated",
                        is_fallback=False,
                        is_ai_generated=True,
                        review_status=item_review_status,
                        reviewed_at=(
                            item_timestamp
                            if item_review_status == BoQItemReviewStatus.PENDING_REVIEW
                            else None
                        ),
                        last_edited_by=clarification.answered_by,
                        last_edited_at=item_timestamp,
                        organization=boq.organization,
                    )
                    new_item.record_audit_event(
                        "clarification_resolved",
                        actor=clarification.answered_by,
                        clarification_id=str(clarification.id),
                        question=clarification.question,
                        qs_response=clarification.response,
                        quantity_calculation=item_data.quantity_calculation,
                    )
                    new_item.save(update_fields=["audit_trail", "updated_at"])
                    created_items.append(new_item)

            clarification.resolution_item_ids = list(clarification.resolution_item_ids or []) + [
                str(item.id) for item in created_items
            ]
            clarification.processing_error = ""
            if follow_up_questions:
                clarification.question = " ".join(follow_up_questions)
                clarification.response = ""
                clarification.status = BoQClarification.Status.PENDING
                clarification.answered_at = None
            else:
                clarification.status = BoQClarification.Status.RESOLVED
                clarification.resolved_at = timezone.now()
            clarification.save(
                update_fields=[
                    "question",
                    "response",
                    "status",
                    "resolution_item_ids",
                    "processing_error",
                    "answered_at",
                    "resolved_at",
                    "updated_at",
                ]
            )
            boq.recalculate_total()
            cls._sync_validation_summary(boq)

        return {
            "status": clarification.status,
            "items": [str(item.id) for item in created_items],
            "follow_up_questions": follow_up_questions,
        }
