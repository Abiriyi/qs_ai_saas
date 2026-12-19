"""Validation shared by generated and clarified AI unit-rate explanations."""

from decimal import Decimal, InvalidOperation


def validate_rate_build_up(explanation, item_rate):
    if not isinstance(explanation, dict):
        raise ValueError("an explainable AI rate build-up is required")
    components = explanation.get("components")
    if not isinstance(components, list) or not components:
        raise ValueError("direct cost components are missing")

    component_total = Decimal("0")
    for component in components:
        if not isinstance(component, dict) or not component.get("name") or not component.get("basis"):
            raise ValueError("each cost component needs a name and cost basis")
        amount = Decimal(str(component["amount_per_unit"]))
        if not amount.is_finite() or amount < 0:
            raise ValueError("component amounts must be finite and non-negative")
        component_total += amount

    subtotal = Decimal(str(explanation["direct_subtotal"]))
    overheads = Decimal(str(explanation["overheads_and_profit"]))
    taxes = Decimal(str(explanation["taxes"]))
    total = Decimal(str(explanation["total_rate"]))
    rate = Decimal(str(item_rate))
    money = Decimal("0.01")

    if min(subtotal, overheads, taxes, total) < 0:
        raise ValueError("rate build-up amounts cannot be negative")
    if component_total.quantize(money) != subtotal.quantize(money):
        raise ValueError("component amounts do not equal direct_subtotal")
    if (subtotal + overheads + taxes).quantize(money) != total.quantize(money):
        raise ValueError("subtotal, overhead/profit, and tax do not add to total_rate")
    if total.quantize(money) != rate.quantize(money):
        raise ValueError("total_rate does not equal the BoQ item rate")
    if explanation.get("currency") != "NGN":
        raise ValueError("currency must be NGN")
    if not explanation.get("pricing_date") or not explanation.get("location"):
        raise ValueError("pricing date and location are required")
    if not isinstance(explanation.get("assumptions"), list):
        raise ValueError("assumptions must be a list")
    if not isinstance(explanation.get("external_sources"), list):
        raise ValueError("external_sources must be a list")
    if not explanation.get("evidence_note"):
        raise ValueError("an evidence note is required")
    try:
        confidence = float(explanation["confidence"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("pricing confidence is required") from exc
    if not 0 <= confidence <= 1:
        raise ValueError("pricing confidence must be between 0 and 1")
    return True
