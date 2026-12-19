# pricing/services/boq_pricing_service.py
"""
Wires the pricing engine to persisted BoQ line items.

Historically the AI generator wrote a ``rate`` straight onto every
:class:`boq.models.BoQItem` and never revisited it, and ``BoQ.total_amount``
was left at its default of ``0`` so the pricing-review screen always showed
``£0.00``. This service closes both gaps:

* it re-prices every item through :class:`PricingPipeline` using AI only, and
* it recalculates ``BoQ.total_amount`` as the sum of item amounts.
"""

import logging
from decimal import Decimal
from django.db import transaction

from audit.services import AuditService
from boq.models import BoQ, BoQItem, BoQSection
from pricing.services.pricing_pipeline import PricingPipeline

logger = logging.getLogger(__name__)


class BoQPricingService:
    """Applies AI-only pricing to a BoQ and keeps ``total_amount`` in sync."""

    @classmethod
    def recalculate_total(cls, boq: BoQ) -> Decimal:
        """
        Recompute ``boq.total_amount`` from the persisted item amounts.

        Uses a DB aggregate so it stays correct regardless of how many items
        were created or edited, and is safe to call repeatedly.
        """
        from django.db.models import Sum

        total = (
            BoQItem._base_manager.filter(
                section__boq=boq,
                deleted_at__isnull=True,
            )
            .aggregate(total=Sum("amount"))
            .get("total")
        )
        total = total or Decimal("0")

        boq.total_amount = total
        boq.save(update_fields=["total_amount", "updated_at"])
        return total

    @classmethod
    def price_boq(cls, boq: BoQ, *, actor=None) -> dict:
        """
        Price every item on ``boq`` through the pricing pipeline and refresh
        the BoQ total. Records a single audit event summarising the run.

        Returns a summary dict: ``{"total": str, "items": int,
        "sources": {...}}``.
        """
        pipeline = PricingPipeline(boq.project)

        priced_items = []

        for section in BoQSection._base_manager.filter(
            boq=boq, deleted_at__isnull=True
        ).order_by("order"):
            for item in BoQItem._base_manager.filter(
                section=section, deleted_at__isnull=True
            ):
                element = item.description or ""
                result = pipeline.price_item(
                    {
                        "element": element,
                        "description": item.description,
                        "unit": item.unit,
                    }
                )
                priced_items.append((item, result))

        # Resolve every rate before writing any of them. If an AI request fails,
        # the existing BoQ and total remain untouched instead of being partly
        # repriced.
        with transaction.atomic():
            for item, result in priced_items:
                # Strict AI pricing: never substitute a library or cached rate.
                # If AI could not price the item, leave its rate untouched and
                # flag it as unmatched for manual review.
                if result["rate"] is not None:
                    item.rate = Decimal(str(result["rate"]))
                    if result.get("rate_explanation"):
                        item.rate_explanation = result["rate_explanation"]
                item.confidence_score = float(result["confidence"])
                item.rate_source = result["source"]
                item.is_fallback = False
                item.save(
                    update_fields=[
                        "rate",
                        "rate_explanation",
                        "confidence_score",
                        "rate_source",
                        "is_fallback",
                        "amount",
                        "updated_at",
                    ]
                )

            total = cls.recalculate_total(boq)

        sources = {"ai_generated": 0, "unmatched": 0}
        item_count = len(priced_items)
        needs_review = 0
        for _item, result in priced_items:
            if result["source"] == "ai_generated":
                sources["ai_generated"] += 1
            elif result["source"] == "unmatched":
                sources["unmatched"] += 1
            if result.get("needs_review"):
                needs_review += 1

        AuditService.pricing(
            "boq_priced",
            boq=boq,
            actor=actor,
            message=(
                f"Priced {item_count} item(s) across {len(sources)} rate source(s)"
                + (f"; {needs_review} need manual review." if needs_review else ".")
            ),
            payload={
                "total": str(total),
                "items": item_count,
                "sources": sources,
                "needs_review": needs_review,
            },
        )

        logger.info(
            "Priced BoQ %s: %d items, total=%s, sources=%s, needs_review=%d",
            boq.id,
            item_count,
            total,
            sources,
            needs_review,
        )

        return {
            "total": str(total),
            "items": item_count,
            "sources": sources,
            "needs_review": needs_review,
        }
