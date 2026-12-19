"""Safe evaluator for AI-reported quantity arithmetic."""

import ast
import operator
from decimal import Decimal, DivisionByZero, InvalidOperation


class QuantityCalculationError(ValueError):
    pass


_BINARY_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY_OPERATORS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def evaluate_quantity_calculation(expression: str) -> Decimal:
    """Evaluate numbers and +, -, *, / without executing arbitrary Python."""
    if not isinstance(expression, str) or not expression.strip():
        raise QuantityCalculationError("Quantity calculation is empty.")

    try:
        parsed = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError) as exc:
        raise QuantityCalculationError("Quantity calculation is not valid arithmetic.") from exc

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            try:
                return Decimal(str(node.value))
            except InvalidOperation as exc:
                raise QuantityCalculationError("Calculation contains an invalid number.") from exc
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPERATORS:
            return _UNARY_OPERATORS[type(node.op)](visit(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPERATORS:
            left = visit(node.left)
            right = visit(node.right)
            if isinstance(node.op, ast.Div) and right == 0:
                raise QuantityCalculationError("Calculation divides by zero.")
            try:
                return _BINARY_OPERATORS[type(node.op)](left, right)
            except (DivisionByZero, InvalidOperation, ZeroDivisionError) as exc:
                raise QuantityCalculationError("Calculation could not be evaluated.") from exc
        raise QuantityCalculationError(
            "Use numbers, parentheses, and only +, -, *, / operations."
        )

    try:
        result = visit(parsed)
    except (InvalidOperation, OverflowError) as exc:
        raise QuantityCalculationError("Calculation could not be evaluated.") from exc
    if not result.is_finite():
        raise QuantityCalculationError("Calculation must produce a finite quantity.")
    return result
