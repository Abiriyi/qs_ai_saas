import logging

from pricing.services.confidence import PricingConfidenceService
from qs_ai_project.ai_pricing import get_rate_from_ai

logger = logging.getLogger(__name__)


class PricingPipeline:

    def __init__(self, project):
        self.project = project

    def price_item(self, item):
        item = dict(item)
        rate_value, source = self._generate_ai_rate(item)
        confidence = PricingConfidenceService.calculate_confidence(source)

        pricing_result = {
            "rate": rate_value,
            "source": source,
            "confidence": confidence,
            "needs_review": confidence < 0.60,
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
            # The project model has no dedicated location field yet. Use its
            # description when present and otherwise ask for a Nigeria-wide
            # indicative rate instead of silently assuming Kaduna.
            location = getattr(self.project, "description", None) or "Nigeria (location not specified)"

        ai_rate = get_rate_from_ai(element, description, unit, location)
        if ai_rate is not None:
            return float(ai_rate), "ai_generated"

        # AI could not price the item; no library fallback.
        return None, "unmatched"
