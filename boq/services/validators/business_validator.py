import logging
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from boq.services.validators.schemas import (
    BoQSchema,
)

from boq.constants.units import VALID_UNITS
from boq.services.quantity_calculation import (
    QuantityCalculationError,
    evaluate_quantity_calculation,
)
from boq.services.validators.rate_build_up import validate_rate_build_up

logger = logging.getLogger(__name__)


@dataclass
class ValidationReport:
    """
    Result returned by the BusinessValidator.
    """

    valid: bool

    errors: list[str] = field(
        default_factory=list
    )

    warnings: list[str] = field(
        default_factory=list
    )


class BusinessValidator:
    """
    Applies Quantity Surveying business rules
    after Pydantic validation.

    Pydantic validates the JSON structure.

    This validator checks whether the BoQ
    makes sense from a QS perspective.
    """

    @classmethod
    def validate(
        cls,
        boq: BoQSchema,
    ) -> ValidationReport:

        report = ValidationReport(
            valid=True
        )

        item_numbers = set()

        for section in boq.sections:

            if not section.items:

                report.warnings.append(
                    f'Section "{section.name}" has no items.'
                )

            for item in section.items:

                # -------------------------
                # Duplicate Item Numbers
                # -------------------------

                if item.item_no in item_numbers:

                    report.errors.append(
                        f'Duplicate item number "{item.item_no}".'
                    )

                item_numbers.add(
                    item.item_no
                )

                # -------------------------
                # Empty Description
                # -------------------------

                if not item.description.strip():

                    report.errors.append(
                        f'Item "{item.item_no}" '
                        "has an empty description."
                    )
                elif len(item.description.strip()) < 35:
                    report.warnings.append(
                        f'Item "{item.item_no}" has a short description; '
                        "check that the BESMM4R work, material, size/grade, "
                        "finish, and location particulars are stated where applicable."
                    )

                # -------------------------
                # Quantity
                # -------------------------

                if item.quantity <= 0:

                    report.errors.append(
                        f'Item "{item.item_no}" '
                        "has zero or negative quantity."
                    )

                calculation = getattr(item, "quantity_calculation", None)
                if not calculation:
                    report.errors.append(
                        f'Item "{item.item_no}" has no auditable quantity calculation.'
                    )
                else:
                    try:
                        calculated_quantity = evaluate_quantity_calculation(calculation)
                        reported_quantity = Decimal(str(item.quantity)).quantize(
                            Decimal("0.001")
                        )
                        if calculated_quantity.quantize(Decimal("0.001")) != reported_quantity:
                            report.errors.append(
                                f'Item "{item.item_no}" reports quantity '
                                f"{reported_quantity}, but its calculation evaluates to "
                                f"{calculated_quantity.quantize(Decimal('0.001'))}."
                            )
                    except (QuantityCalculationError, InvalidOperation, ValueError) as exc:
                        report.errors.append(
                            f'Item "{item.item_no}" has an invalid quantity calculation: {exc}'
                        )

                # -------------------------
                # Unit
                # -------------------------

                if item.unit.strip().lower() not in VALID_UNITS:

                    report.warnings.append(
                        f'Item "{item.item_no}" '
                        f'uses uncommon unit "{item.unit}".'
                    )

                # -------------------------
                # Confidence
                # -------------------------

                if item.confidence < 0.60:

                    report.warnings.append(
                        f'Item "{item.item_no}" '
                        "has low AI confidence."
                    )

                # -------------------------
                # Missing Rate
                # -------------------------

                if item.rate < 0:

                    report.errors.append(
                        f'Item "{item.item_no}" '
                        "has negative rate."
                    )

                explanation = getattr(item, "rate_explanation", None)
                try:
                    validate_rate_build_up(explanation, item.rate)
                    if not explanation.get("external_sources"):
                        report.warnings.append(
                            f'Item "{item.item_no}" rate is an AI market estimate '
                            "with no external quotation or market source attached."
                        )
                except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
                    report.errors.append(
                        f'Item "{item.item_no}" has an invalid rate build-up: {exc}'
                    )

        report.valid = (
            len(report.errors) == 0
        )

        logger.info(
            "Business validation completed "
            "(errors=%s warnings=%s)",
            len(report.errors),
            len(report.warnings),
        )

        return report
