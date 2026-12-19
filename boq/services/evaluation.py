"""Compare an AI BoQ with a QS-prepared reference BoQ."""

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

from boq.models import BoQItem
from boq.services.quantity_calculation import (
    QuantityCalculationError,
    evaluate_quantity_calculation,
)

UNIT_ALIASES = {
    "m²": "m2",
    "sq m": "m2",
    "sqm": "m2",
    "m³": "m3",
    "cu m": "m3",
    "cum": "m3",
    "lm": "m",
    "lin m": "m",
    "no": "nr",
    "no.": "nr",
    "number": "nr",
    "each": "nr",
}


def _canonical_unit(value):
    unit = " ".join(str(value or "").strip().lower().split())
    return UNIT_ALIASES.get(unit, unit)


def _normalized_text(value):
    value = unicodedata.normalize("NFKC", str(value or "")).lower()
    tokens = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", value)
    return " ".join(tokens)


def _similarity(left, right):
    left = _normalized_text(left)
    right = _normalized_text(right)
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _percent_error(candidate, reference):
    reference = Decimal(str(reference))
    if reference == 0:
        return None
    return float(abs(Decimal(str(candidate)) - reference) / abs(reference) * 100)


def evaluate_boq_pair(candidate_boq, reference_boq, *, threshold=0.72):
    """Return deterministic coverage, quantity, rate, and calculation metrics."""
    candidates = list(
        BoQItem._base_manager.filter(
            section__boq=candidate_boq,
            deleted_at__isnull=True,
        ).select_related("section")
    )
    references = list(
        BoQItem._base_manager.filter(
            section__boq=reference_boq,
            deleted_at__isnull=True,
        ).select_related("section")
    )

    possible = []
    for reference in references:
        for candidate in candidates:
            if _canonical_unit(candidate.unit) != _canonical_unit(reference.unit):
                continue
            description_score = _similarity(candidate.description, reference.description)
            section_score = _similarity(candidate.section.name, reference.section.name)
            item_no_score = 1.0 if candidate.item_no.strip().casefold() == reference.item_no.strip().casefold() else 0.0
            source_score = 1.0 if (
                candidate.source_reference
                and reference.source_reference
                and _normalized_text(candidate.source_reference) == _normalized_text(reference.source_reference)
            ) else 0.0
            score = (
                description_score * 0.67
                + section_score * 0.10
                + item_no_score * 0.13
                + source_score * 0.10
            )
            if score >= threshold:
                possible.append((score, reference, candidate, description_score))

    possible.sort(key=lambda pair: pair[0], reverse=True)
    matched_reference_ids = set()
    matched_candidate_ids = set()
    matched = []
    for score, reference, candidate, description_score in possible:
        if reference.id in matched_reference_ids or candidate.id in matched_candidate_ids:
            continue
        matched_reference_ids.add(reference.id)
        matched_candidate_ids.add(candidate.id)
        row = {
            "reference_item_id": str(reference.id),
            "reference_item_no": reference.item_no,
            "candidate_item_id": str(candidate.id),
            "candidate_item_no": candidate.item_no,
            "unit": _canonical_unit(reference.unit),
            "match_score": round(score, 4),
            "description_similarity": round(description_score, 4),
            "reference_quantity": str(reference.quantity),
            "candidate_quantity": str(candidate.quantity),
            "quantity_error_percent": _percent_error(candidate.quantity, reference.quantity),
            "reference_rate": str(reference.rate),
            "candidate_rate": str(candidate.rate),
            "rate_error_percent": _percent_error(candidate.rate, reference.rate),
            "reference_amount": str(reference.amount),
            "candidate_amount": str(candidate.amount),
            "amount_error_percent": _percent_error(candidate.amount, reference.amount),
        }
        matched.append(row)

    candidate_count = len(candidates)
    reference_count = len(references)
    match_count = len(matched)
    precision = match_count / candidate_count if candidate_count else 0.0
    recall = match_count / reference_count if reference_count else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if precision + recall else 0.0

    def mean_percent(key):
        values = [row[key] for row in matched if row[key] is not None]
        return round(sum(values) / len(values), 3) if values else None

    candidate_total = sum((Decimal(str(item.amount)) for item in candidates), Decimal("0"))
    reference_total = sum((Decimal(str(item.amount)) for item in references), Decimal("0"))
    total_error = _percent_error(candidate_total, reference_total)

    formula_present = 0
    formula_valid = 0
    for item in candidates:
        if not item.quantity_calculation:
            continue
        formula_present += 1
        try:
            computed = evaluate_quantity_calculation(item.quantity_calculation).quantize(Decimal("0.001"))
            reported = Decimal(str(item.quantity)).quantize(Decimal("0.001"))
            if computed == reported:
                formula_valid += 1
        except (QuantityCalculationError, InvalidOperation, ValueError):
            continue

    metrics = {
        "candidate_item_count": candidate_count,
        "reference_item_count": reference_count,
        "matched_item_count": match_count,
        "unmatched_candidate_count": candidate_count - match_count,
        "uncovered_reference_count": reference_count - match_count,
        "item_precision_pct": round(precision * 100, 2),
        "item_recall_pct": round(recall * 100, 2),
        "item_f1_pct": round(f1 * 100, 2),
        "mean_description_similarity_pct": round(
            sum(row["description_similarity"] for row in matched) / match_count * 100,
            2,
        ) if match_count else None,
        "mean_quantity_error_pct": mean_percent("quantity_error_percent"),
        "mean_unit_rate_error_pct": mean_percent("rate_error_percent"),
        "mean_line_amount_error_pct": mean_percent("amount_error_percent"),
        "overall_total_error_pct": total_error,
        "quantity_formula_coverage_pct": round(formula_present / candidate_count * 100, 2) if candidate_count else 0.0,
        "quantity_formula_arithmetic_accuracy_pct": round(formula_valid / formula_present * 100, 2) if formula_present else None,
        "matching_threshold": threshold,
        "matching_method": "greedy description, section, item-number and source-reference similarity with exact normalized units",
    }
    details = {
        "matches": matched,
        "uncovered_reference_items": [
            {"item_no": item.item_no, "description": item.description, "unit": item.unit}
            for item in references if item.id not in matched_reference_ids
        ],
        "unmatched_candidate_items": [
            {"item_no": item.item_no, "description": item.description, "unit": item.unit}
            for item in candidates if item.id not in matched_candidate_ids
        ],
    }
    return metrics, details
