from decimal import Decimal

from django.core.cache import cache

from pricing.models import RateAudit, RateLibrary
from qs_ai_project.ai_pricing import get_rate_from_ai


class PricingService:

    @staticmethod
    def get_rate(*, organization=None, project=None, element, description="", unit="", location="Kaduna"):
        return float(get_rate_from_ai(element, description, unit, location))

    @staticmethod
    def store_ai_rate(*, organization, project, element, description="", unit="", rate, location="Kaduna"):
        rate_value = Decimal(str(rate))

        obj, _created = RateLibrary.objects.update_or_create(
            organization=organization,
            project=project,
            element=element,
            unit=unit,
            defaults={
                "description": description,
                "location": location,
                "base_rate": rate_value,
                "source": "ai",
                "review_status": "approved",
                "is_active": True,
                "confidence_score": 0.5,
            },
        )

        RateAudit.objects.create(
            organization=organization,
            project=project,
            rate=obj,
            old_rate=obj.base_rate,
            new_rate=rate_value,
            action="ai_generate",
            source="ai",
        )

        cache.set(
            f"org:{organization.id}:rate:{element}:{unit}",
            float(rate_value),
            86400,
        )

        return obj
