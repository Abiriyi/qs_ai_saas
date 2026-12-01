# boq/services/generation_service.py
from django.conf import settings

import time

from dataclasses import dataclass

import logging

from boq.models import BoQ, BoQStatus

from boq.services.ai_generator import (
    BoQAIGenerator,
)

from boq.services.boq_builder import (
    build_boq_from_engine,
)

from boq.services.validators.pydantic_validator import (
    PydanticValidator,
)

from boq.services.validators.business_validator import (
    BusinessValidator,
    ValidationReport,
)

from boq.services.confidence.confidence_service import (
    ConfidenceService,
    ConfidenceResult,
)
from boq.services.workflow import BoQWorkflowService

logger = logging.getLogger(__name__)

@dataclass
class GenerationResult:

    boq: BoQ

    raw_ai_json: dict

    validation_report: ValidationReport

    confidence_report: ConfidenceResult

    processing_time: float

    ai_model: str

    ai_tokens: int | None = None

    is_fallback: bool = False


class BoQGenerationService:

    """
    Responsible for the complete
    AI BoQ generation workflow.
    """

    @classmethod
    def generate(
        cls,
        *,
        text: str,
        project,
        user,
    ) -> GenerationResult:

        start = time.perf_counter()

        logger.info(
            "Starting AI BoQ generation "
            "for project %s",
            project.id,
        )

        #
        # STEP 1
        # AI Generation
        #

        generator = BoQAIGenerator()

        raw_json = generator.generate(text)

        is_fallback = raw_json.get("_generation_method") == "fallback_template"

        if is_fallback:
            logger.warning(
                "Using fallback template BoQ (reason: %s). "
                "AI generation was unavailable.",
                raw_json.get("_fallback_reason", "unknown"),
            )
        else:
            logger.info(
                "AI generation completed successfully."
            )

        # Strip internal metadata fields before schema validation.
        validated_data = {k: v for k, v in raw_json.items() if not k.startswith("_")}

        #
        # STEP 2
        # Pydantic validation
        #

        validated_schema = (
            PydanticValidator.validate(
                validated_data
            )
        )

        #
        # STEP 3
        # Business validation
        #

        validation_report = (
            BusinessValidator.validate(
                validated_schema
            )
        )

        logger.info(
            "Business validation completed (%d errors, %d warnings).",
            len(validation_report.errors),
            len(validation_report.warnings),
        )

        #
        # Log detailed validation messages
        #

        if validation_report.errors:
            logger.warning(
                "Validation errors: %s",
                validation_report.errors,
            )

        if validation_report.warnings:
            logger.info(
                "Validation warnings: %s",
                validation_report.warnings,
            )

        #
        # Continue processing even if there are business errors.
        # The QS will review these before approval.
        #

        if not validation_report.valid:
            logger.warning(
                "Draft BoQ contains business validation errors and requires QS review."
            )

        # STEP 4
        # Confidence Assessment
        #

        if is_fallback:
            # Fallback BoQs use low confidence — the QS must review.
            confidence_report = ConfidenceResult(
                overall_score=30.0,
                ai_score=30.0,
                business_score=30.0,
                description_score=30.0,
                quantity_score=30.0,
                unit_score=30.0,
                recommendations=["Fallback template — AI generation unavailable. Manual QS review required."],
            )
        else:
            confidence_report = (
                ConfidenceService.assess(
                    validated_schema,
                    validation_report,
                )
            )

        logger.info(
            "Confidence %.2f%%",
            confidence_report.overall_score,
        )

        #
        # STEP 5
        # Persist Draft BoQ
        #

        boq = build_boq_from_engine(
            data=validated_schema.model_dump(),
            project=project,
            user=user,
            confidence_score=confidence_report.overall_score,
            ai_model="fallback_template" if is_fallback else settings.OPENAI_MODEL,
            generation_time=None,
            validation_summary={
                "valid": validation_report.valid,
                "errors": list(validation_report.errors),
                "warnings": list(validation_report.warnings),
                "is_fallback": is_fallback,
                "fallback_reason": raw_json.get("_fallback_reason", "") if is_fallback else "",
            },
        )

        processing_time = (
            time.perf_counter() - start
        )
        boq.generation_time = processing_time
        boq.save(
            update_fields=[
                "generation_time",
                "updated_at",
            ]
        )

        logger.info(
            "Draft BoQ %s generated in %.2f seconds",
            boq.id,
            processing_time,
        )

        return GenerationResult(
            boq=boq,
            raw_ai_json=raw_json,
            validation_report=validation_report,
            confidence_report=confidence_report,
            processing_time=processing_time,
            ai_model="fallback_template" if is_fallback else settings.OPENAI_MODEL,
            ai_tokens=None,
            is_fallback=is_fallback,
        )

    @classmethod
    def finish_safely(
        cls,
        *,
        text: str,
        project,
        user,
    ) -> dict:
        """
        Generate a BoQ, apply the validation/confidence gate, and then
        submit the draft to QS review. This prevents unsafe auto-approval.
        """
        result = cls.generate(
            text=text,
            project=project,
            user=user,
        )

        boq = BoQWorkflowService.submit_for_review(result.boq)
        if getattr(boq, "status", None) != BoQStatus.REVIEW_PENDING:
            boq.status = BoQStatus.REVIEW_PENDING

        safe_result = {
            "boq_id": str(boq.id),
            "status": boq.status,
            "review_required": True,
            "auto_approved": False,
            "validation_valid": result.validation_report.valid,
            "confidence_score": result.confidence_report.overall_score,
            "errors": list(result.validation_report.errors),
            "warnings": list(result.validation_report.warnings),
            "is_fallback": getattr(result, "is_fallback", False),
            "fallback_reason": (
                result.raw_ai_json.get("_fallback_reason", "")
                if getattr(result, "is_fallback", False)
                else ""
            ),
        }

        logger.info(
            "Safe BoQ finish completed for project %s: status=%s, confidence=%.2f, valid=%s",
            project.id,
            boq.status,
            result.confidence_report.overall_score,
            result.validation_report.valid,
        )

        return safe_result

        