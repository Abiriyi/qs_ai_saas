import logging

from pricing.services.confidence import PricingConfidenceService
from qs_ai_project.ai_pricing import get_rate_from_ai

logger = logging.getLogger(__name__)


class PricingPipeline:

    def __init__(self, project):
        self.project = project

    def price_item(self, item):
        item = dict(item)
        rate_value, source, rate_explanation = self._generate_ai_rate(item)
        confidence = PricingConfidenceService.calculate_confidence(source)
        if rate_explanation:
            confidence = min(
                confidence,
                float(rate_explanation.get("confidence", confidence)),
            )

        pricing_result = {
            "rate": rate_value,
            "source": source,
            "confidence": confidence,
            "needs_review": confidence < 0.60,
            "rate_explanation": rate_explanation,
        }

        tenant_id = getattr(getattr(self.project, "organization", None), "id", None)
        logger.info(
            "pricing_completed",
            extra={
                "tenant_id": str(tenant_id) if tenant_id else None,
                "project_id": str(getattr(self.project, "id", "")),
                "item_description": item.get("description") or item.get("element") or "",
                "source": source,
                "confidence": confidence,
            },
        )

        return pricing_result

    def _generate_ai_rate(self, item):
        """Return an AI-generated unit rate; no fallback to the rate library."""
        element = item.get("element") or item.get("description") or ""
        description = item.get("description") or element
        unit = item.get("unit") or ""
        location = item.get("location") or getattr(self.project, "location", None)
        if not location:
            # Project descriptions often contain scope text, not a location.
            # Avoid sending that text as pricing context or pretending it is
            # a market location.
            location = "Nigeria (location not specified)"

        ai_pricing = get_rate_from_ai(
            element,
            description,
            unit,
            location,
            include_explanation=True,
        )
        if isinstance(ai_pricing, dict):
            return float(ai_pricing["total_rate"]), "ai_generated", ai_pricing
        if ai_pricing is not None:
            # Compatibility for integrations that still return a numeric rate.
            return float(ai_pricing), "ai_generated", None

        # AI could not price the item; no library fallback.
        return None, "unmatched", None
