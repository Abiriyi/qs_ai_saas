# boq/services/generation_service.py
import time

from dataclasses import dataclass

import logging
from pydantic import ValidationError

from boq.models import BoQ, BoQStatus

from boq.services.ai_generator import (
    BoQAIGenerator,
)

from boq.services.boq_builder import (
    build_boq_from_engine,
)
from boq.services.drawing_vision_extractor import DrawingVisionExtractor
from boq.models import DrawingEvidence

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
        drawing_documents=None,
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

        generation_text = text
        if drawing_documents is not None:
            visual_evidence = DrawingVisionExtractor.extract_documents(
                drawing_documents
            )
            if visual_evidence:
                generation_text = (
                    f"{text}\n\n--- AI visual drawing extraction evidence ---\n"
                    f"{visual_evidence}"
                )

        generator = BoQAIGenerator()

        validation_feedback = None
        for attempt in range(2):
            attempt_text = generation_text
            if validation_feedback:
                attempt_text += (
                    "\n\n--- CORRECTION REQUIRED ---\n"
                    "Your previous JSON failed the checks listed below. Return a "
                    "complete corrected BoQ JSON. Preserve source evidence, do not "
                    "invent dimensions, and ensure every emitted item has positive "
                    "numeric quantity/rate, exact take-off arithmetic, and a "
                    "reconciled non-negative rate build-up. Put unmeasurable work "
                    "in clarifications instead of emitting zero or null quantities.\n"
                    f"Validation feedback:\n{validation_feedback}"
                )

            raw_json = generator.generate(attempt_text)
            raw_json = cls._group_sections(raw_json)
            new_clarifications = cls._check_coverage(raw_json, project)
            raw_json.setdefault("clarifications", []).extend(new_clarifications)
            logger.info(
                "AI BoQ generation completed with model %s (attempt %d/2).",
                generator.model,
                attempt + 1,
            )

            try:
                validated_schema = PydanticValidator.validate(raw_json)
            except ValidationError as exc:
                if attempt == 0:
                    validation_feedback = str(exc)
                    logger.warning("AI BoQ schema validation failed; requesting one correction.")
                    continue
                raise

            submitted_evidence_ids = {
                str(evidence_id)
                for section in validated_schema.sections
                for item in section.items
                for evidence_id in item.source_evidence_ids
            }
            submitted_evidence_ids.update(
                str(evidence_id)
                for clarification in validated_schema.clarifications
                for evidence_id in clarification.source_evidence_ids
            )
            if submitted_evidence_ids:
                valid_evidence_ids = {
                    str(evidence_id)
                    for evidence_id in DrawingEvidence.objects.filter(
                        document__project=project
                    ).values_list("id", flat=True)
                }
                unknown_ids = submitted_evidence_ids - valid_evidence_ids
                if unknown_ids:
                    raise ValueError(
                        "AI referenced drawing evidence not belonging to this project: "
                        + ", ".join(sorted(unknown_ids))
                    )

            validation_report = BusinessValidator.validate(validated_schema)
            logger.info(
                "Business validation completed (%d errors, %d warnings).",
                len(validation_report.errors),
                len(validation_report.warnings),
            )
            if validation_report.errors:
                logger.warning("Validation errors: %s", validation_report.errors)
            if validation_report.warnings:
                logger.info("Validation warnings: %s", validation_report.warnings)

            if validation_report.valid:
                break
            if attempt == 0:
                validation_feedback = "\n".join(validation_report.errors)
                logger.warning("BoQ failed business validation; requesting one correction.")
                continue
            raise ValueError(
                "AI-generated BoQ failed business validation after one correction: "
                + "; ".join(validation_report.errors)
            )

        # STEP 4
        # Confidence Assessment
        #

        confidence_report = ConfidenceService.assess(
            validated_schema,
            validation_report,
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
            ai_model=generator.model,
            generation_time=None,
            validation_summary={
                "valid": validation_report.valid,
                "errors": list(validation_report.errors),
                "warnings": list(validation_report.warnings),
                "clarifications": [
                    clarification.model_dump(mode="json")
                    for clarification in validated_schema.clarifications
                ],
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
            ai_model=generator.model,
            ai_tokens=None,
        )

    @classmethod
    def finish_safely(
        cls,
        *,
        text: str,
        project,
        user,
        drawing_documents=None,
    ) -> dict:
        """
        Generate a BoQ, apply the validation/confidence gate, and then
        submit the draft to QS review. This prevents unsafe auto-approval.
        """
        generate_kwargs = {"text": text, "project": project, "user": user}
        if drawing_documents is not None:
            generate_kwargs["drawing_documents"] = drawing_documents
        result = cls.generate(**generate_kwargs)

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
            "clarifications": list(result.raw_ai_json.get("clarifications", [])),
        }

        logger.info(
            "Safe BoQ finish completed for project %s: status=%s, confidence=%.2f, valid=%s",
            project.id,
            boq.status,
            result.confidence_report.overall_score,
            result.validation_report.valid,
        )

        return safe_result


    @staticmethod
    def _group_sections(data: dict) -> dict:
        """
        Group items into standardized section names.
        """
        from boq.services.utils import normalize_section_name
        
        grouped = {}
        for section in data.get("sections", []):
            name = normalize_section_name(section.get("name", "Unclassified"))
            if name not in grouped:
                grouped[name] = []
            grouped[name].extend(section.get("items", []))
            
        new_sections = []
        for name, items in grouped.items():
            new_sections.append({"name": name, "items": items})
            
        data["sections"] = new_sections
        return data

    @staticmethod
    def _check_coverage(data: dict, project) -> list:
        """
        Checks for coverage gaps between drawing evidence and BoQ items.
        """
        try:
            from boq.models import DrawingEvidence

            evidence_ids = {
                str(evidence.id)
                for evidence in DrawingEvidence.objects.filter(
                    document__project=project
                )
            }
        except Exception:
            # Database unavailable or project is not a real instance;
            # cannot determine uncovered evidence, so skip coverage check.
            return []

        used_evidence_ids = set()
        for section in data.get("sections", []):
            for item in section.get("items", []):
                used_evidence_ids.update(item.get("source_evidence_ids", []))

        for clarification in data.get("clarifications", []):
            used_evidence_ids.update(clarification.get("source_evidence_ids", []))

        missing_evidence = evidence_ids - used_evidence_ids

        new_clarifications = []
        for evidence_id in missing_evidence:
            new_clarifications.append(
                {
                    "question": "This drawing evidence was not covered in the BoQ. Please review and add relevant items if necessary.",
                    "work_scope": "Uncovered drawing evidence",
                    "source_reference": None,
                    "source_evidence": "Uncovered evidence id: " + evidence_id,
                    "source_evidence_ids": [evidence_id],
                }
            )

        return new_clarifications


