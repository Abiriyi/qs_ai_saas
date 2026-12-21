from decimal import Decimal

from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from boq.models import BoQ, BoQItem, BoQSection
from core.tenant import reset_current_org, set_current_org
from pricing.services.boq_pricing_service import BoQPricingService
from pricing.services.pricing_pipeline import PricingPipeline
from projects.models import Project
from qs_ai_project.ai_pricing import get_rate_from_library
from users.models import Organization, User


class PricingIntegrationTests(SimpleTestCase):
    def test_library_lookup_returns_rate(self):
        rate = get_rate_from_library("Blockwork", unit="m2", location="Kaduna")

        self.assertIsNotNone(rate)
        self.assertGreater(rate, 0)

    @patch("pricing.services.pricing_pipeline.get_rate_from_ai", return_value=None)
    def test_pipeline_returns_rate_with_confidence(self, ai_rate):
        project = type("Project", (), {"organization": type("Org", (), {"id": "org-123"})()})()
        item = {
            "element": "Blockwork",
            "description": "Blockwork to external walls",
            "unit": "m2",
            "location": "Kaduna",
        }

        result = PricingPipeline(project).price_item(item)

        self.assertIn("rate", result)
        self.assertIn("source", result)
        self.assertIn("confidence", result)
        self.assertGreaterEqual(result["confidence"], 0)

    @patch(
        "pricing.services.pricing_pipeline.get_rate_from_ai",
        return_value={
            "total_rate": 115.0,
            "confidence": 0.42,
            "currency": "NGN",
            "components": [{"name": "Materials", "amount_per_unit": "100.00", "basis": "AI estimate"}],
        },
    )
    def test_pipeline_preserves_explanation_and_uses_its_confidence(self, ai_rate):
        project = type("Project", (), {"organization": type("Org", (), {"id": "org-123"})()})()

        result = PricingPipeline(project).price_item(
            {"description": "Concrete blockwork", "unit": "m2"}
        )

        self.assertEqual(result["rate"], 115.0)
        self.assertEqual(result["confidence"], 0.42)
        self.assertEqual(result["rate_explanation"]["currency"], "NGN")
        ai_rate.assert_called_once()
        self.assertTrue(ai_rate.call_args.kwargs["include_explanation"])


class BoQTotalAmountTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Pricing Org", type="firm")
        self.user = User.objects.create_user(
            email="pricer@example.com",
            organization=self.organization,
            password="strong-pass-123",
        )
        self.token = set_current_org(self.organization)
        self.project = Project.objects.create(
            organization=self.organization,
            created_by=self.user,
            name="Pricing project",
        )
        self.boq = BoQ.objects.create(
            organization=self.organization,
            project=self.project,
            name="Estimate",
            status="draft",
        )
        self.section = BoQSection.objects.create(
            organization=self.organization,
            boq=self.boq,
            name="Substructure",
            order=1,
        )

    def tearDown(self):
        reset_current_org(self.token)

    def test_recalculate_total_sums_item_amounts(self):
        BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no="A1",
            description="Excavation",
            unit="m3",
            quantity=Decimal("10"),
            rate=Decimal("50"),
            amount=Decimal("500"),
        )
        BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no="A2",
            description="Concrete",
            unit="m3",
            quantity=Decimal("4"),
            rate=Decimal("100"),
            amount=Decimal("400"),
        )

        total = BoQPricingService.recalculate_total(self.boq)
        self.boq.refresh_from_db()

        self.assertEqual(total, Decimal("900"))
        self.assertEqual(self.boq.total_amount, Decimal("900"))

    @patch("pricing.services.pricing_pipeline.get_rate_from_ai", return_value=None)
    def test_price_boq_sets_total_and_audits(self, ai_rate):
        BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no="B1",
            description="Blockwork",
            unit="m2",
            quantity=Decimal("20"),
            rate=Decimal("0"),
            amount=Decimal("0"),
        )

        summary = BoQPricingService.price_boq(self.boq, actor=self.user)
        self.boq.refresh_from_db()

        self.assertEqual(summary["items"], 1)
        # Strict AI: AI could not price the item and there is no library
        # fallback, so the item's rate stays 0 and the total is 0.
        self.assertEqual(self.boq.total_amount, Decimal("0"))
        self.assertEqual(summary["sources"].get("unmatched"), 1)
        self.assertEqual(summary["needs_review"], 1)
        from audit.models import AuditEvent

        self.assertTrue(
            AuditEvent.objects.filter(action="boq_priced", category="pricing").exists()
        )


class PricingZeroRateRegressionTests(TestCase):
    """
    Regression: when no rate can be found (library + AI both miss), pricing
    must NOT zero out an existing valid rate. The item's original rate must be
    preserved and flagged ``unmatched`` / ``needs_review`` for manual review.
    """

    def setUp(self):
        self.organization = Organization.objects.create(name="Zero Org", type="firm")
        self.user = User.objects.create_user(
            email="zero@example.com",
            organization=self.organization,
            password="strong-pass-123",
        )
        self.token = set_current_org(self.organization)
        self.project = Project.objects.create(
            organization=self.organization,
            created_by=self.user,
            name="Zero project",
        )
        self.boq = BoQ.objects.create(
            organization=self.organization,
            project=self.project,
            name="Estimate",
            status="draft",
        )
        self.section = BoQSection.objects.create(
            organization=self.organization,
            boq=self.boq,
            name="Substructure",
            order=1,
        )

    def tearDown(self):
        reset_current_org(self.token)

    def test_price_item_returns_none_and_needs_review_when_no_rate_found(self):
        # Force both the CSV library and the AI lookup to miss.
        pipeline = PricingPipeline(self.project)
        with patch(
            "pricing.services.pricing_pipeline.get_rate_from_ai",
            return_value=None,
        ):
            result = pipeline.price_item(
                {
                    "element": "Mystery Widget",
                    "description": "Mystery Widget",
                    "unit": "ea",
                }
            )

        # Not a zero rate -- "could not price".
        self.assertIsNone(result["rate"])
        self.assertEqual(result["source"], "unmatched")
        self.assertTrue(result["needs_review"])

    def test_price_boq_preserves_existing_rate_when_no_rate_found(self):
        # An item with a valid pre-existing rate (e.g. from AI generation).
        BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no="Z1",
            description="Mystery Widget",
            unit="ea",
            quantity=Decimal("5"),
            rate=Decimal("7000"),
            amount=Decimal("35000"),
        )
        self.boq.recalculate_total()
        self.boq.refresh_from_db()
        self.assertEqual(self.boq.total_amount, Decimal("35000"))

        with patch(
            "pricing.services.pricing_pipeline.get_rate_from_ai",
            return_value=None,
        ):
            summary = BoQPricingService.price_boq(self.boq, actor=self.user)

        item = BoQItem._base_manager.get(item_no="Z1")
        self.boq.refresh_from_db()

        # Strict AI: the existing rate is untouched (not substituted), and the
        # item is flagged unmatched for manual review.
        self.assertEqual(item.rate, Decimal("7000"))
        self.assertEqual(self.boq.total_amount, Decimal("35000"))
        self.assertEqual(summary["sources"].get("unmatched"), 1)
        self.assertEqual(summary["needs_review"], 1)

