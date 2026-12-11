from types import SimpleNamespace
from unittest.mock import Mock, patch

from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.conf import settings
from rest_framework.test import APIRequestFactory
from pydantic import ValidationError

from boq.api.views import (
    BoQDetailView,
    BoQItemDetailView,
    BoQItemListView,
    BoQListView,
    BoQSectionDetailView,
    BoQSectionListView,
)
from boq.models import BoQ, BoQItem, BoQItemReviewStatus, BoQSection
from boq.services.generation_service import BoQGenerationService
from boq.services.validators.pydantic_validator import PydanticValidator
from boq.services.workflow import BoQWorkflowService
from core.tenant import reset_current_org, set_current_org
from projects.models import Project
from users.models import Organization, User


class OpenAISettingsConfigurationTest(SimpleTestCase):
    def test_openai_settings_are_exposed_to_django(self):
        self.assertTrue(hasattr(settings, "OPENAI_API_KEY"))
        self.assertTrue(settings.OPENAI_API_KEY)
        self.assertEqual(settings.OPENAI_MODEL, "gpt-4.1")


class BoQGenerationServiceTest(SimpleTestCase):
    def test_generation_time_is_calculated_after_boq_persistence(self):
        project = Mock()
        project.id = "project-id"
        user = Mock()
        boq = Mock()
        validated_schema = Mock()
        validated_schema.model_dump.return_value = {"sections": []}
        validation_report = SimpleNamespace(
            valid=True,
            errors=[],
            warnings=[],
        )
        confidence_report = SimpleNamespace(overall_score=90.0)

        with (
            patch(
                "boq.services.generation_service.time.perf_counter",
                side_effect=[10.0, 12.5],
            ),
            patch(
                "boq.services.generation_service.BoQAIGenerator"
            ) as generator_class,
            patch(
                "boq.services.generation_service.PydanticValidator.validate",
                return_value=validated_schema,
            ),
            patch(
                "boq.services.generation_service.BusinessValidator.validate",
                return_value=validation_report,
            ),
            patch(
                "boq.services.generation_service.ConfidenceService.assess",
                return_value=confidence_report,
            ),
            patch(
                "boq.services.generation_service.build_boq_from_engine",
                return_value=boq,
            ) as build_boq,
        ):
            generator_class.return_value.generate.return_value = {
                "sections": []
            }

            result = BoQGenerationService.generate(
                text="source text",
                project=project,
                user=user,
            )

        self.assertEqual(result.processing_time, 2.5)
        self.assertEqual(boq.generation_time, 2.5)
        boq.save.assert_called_once_with(
            update_fields=["generation_time", "updated_at"]
        )
        self.assertIsNone(
            build_boq.call_args.kwargs["generation_time"]
        )

    def test_finish_safely_submits_generation_for_review(self):
        project = Mock()
        project.id = "project-id"
        user = Mock()
        boq = Mock()
        boq.status = "draft"
        result = SimpleNamespace(
            boq=boq,
            validation_report=SimpleNamespace(valid=False, errors=["bad"], warnings=[]),
            confidence_report=SimpleNamespace(overall_score=55.0),
        )

        with (
            patch.object(
                BoQGenerationService,
                "generate",
                return_value=result,
            ) as generate_mock,
            patch(
                "boq.services.generation_service.BoQWorkflowService.submit_for_review",
                return_value=boq,
            ) as submit_review_mock,
        ):
            safe_result = BoQGenerationService.finish_safely(
                text="source text",
                project=project,
                user=user,
            )

        self.assertEqual(safe_result["status"], "review_pending")
        self.assertFalse(safe_result["auto_approved"])
        generate_mock.assert_called_once_with(
            text="source text",
            project=project,
            user=user,
        )
        submit_review_mock.assert_called_once_with(boq)


class BoQItemSchemaTest(SimpleTestCase):
    def test_fallback_metadata_is_accepted_but_unknown_fields_are_rejected(self):
        data = {
            "sections": [
                {
                    "name": "Preliminaries",
                    "items": [
                        {
                            "item_no": "1.1",
                            "description": "Site establishment",
                            "unit": "item",
                            "quantity": 1,
                            "rate": 100,
                            "confidence": 0.3,
                            "is_fallback": True,
                            "rate_source": "rate_library_csv",
                        }
                    ],
                }
            ]
        }

        schema = PydanticValidator.validate(data)

        item = schema.sections[0].items[0]
        self.assertTrue(item.is_fallback)
        self.assertEqual(item.rate_source, "rate_library_csv")

        data["sections"][0]["items"][0]["unexpected"] = True
        with self.assertRaises(ValidationError):
            PydanticValidator.validate(data)


class ApplyDefaultsTest(SimpleTestCase):
    """Tests for _apply_defaults in the AI generator."""

    def test_apply_defaults_marks_defaulted_items_as_fallback(self):
        from boq.services.ai_generator import _apply_defaults

        default_lookup = {
            "C.1": {
                "item_no": "C.1",
                "description": "Concrete blinding 50mm thick",
                "unit": "m²",
                "quantity": 0,
                "rate": 35000.0,
                "confidence": 0.5,
            }
        }

        data = {
            "sections": [
                {
                    "name": "C. Concrete Works",
                    "items": [
                        {
                            "item_no": "C.1",
                            "description": "",
                            "unit": "m²",
                            "quantity": 0,
                            "rate": 0,
                            "confidence": 0,
                        }
                    ],
                }
            ]
        }

        with patch(
            "boq.services.ai_generator.get_rate_from_library_with_fallback",
            return_value=None,
        ):
            result = _apply_defaults(data, default_lookup)

        item = result["sections"][0]["items"][0]
        self.assertTrue(item["is_fallback"])
        self.assertEqual(item["rate_source"], "measurement_context_yaml")
        self.assertEqual(item["quantity"], 1.0)  # default qty was 0, so 1.0 fallback
        self.assertEqual(item["rate"], 35000.0)
        self.assertEqual(item["description"], "Concrete blinding 50mm thick")

    def test_apply_defaults_rate_from_library_sets_rate_source(self):
        from boq.services.ai_generator import _apply_defaults

        default_lookup = {
            "C.1": {
                "item_no": "C.1",
                "description": "Concrete blinding",
                "unit": "m²",
                "quantity": 50,
                "rate": 0,
                "confidence": 0.5,
            }
        }

        data = {
            "sections": [
                {
                    "name": "C. Concrete Works",
                    "items": [
                        {
                            "item_no": "C.1",
                            "description": "Concrete blinding",
                            "unit": "m²",
                            "quantity": 50,
                            "rate": 0,
                            "confidence": 0.8,
                        }
                    ],
                }
            ]
        }

        with patch(
            "boq.services.ai_generator.get_rate_from_library_with_fallback",
            return_value=40000.0,
        ):
            result = _apply_defaults(data, default_lookup)

        item = result["sections"][0]["items"][0]
        self.assertTrue(item["is_fallback"])
        self.assertEqual(item["rate_source"], "rate_library_csv")
        self.assertEqual(item["rate"], 40000.0)
        self.assertFalse(item["quantity"] == 1.0)  # quantity was already valid

    def test_ai_extracted_item_not_marked_fallback(self):
        from boq.services.ai_generator import _apply_defaults

        default_lookup = {
            "C.1": {
                "item_no": "C.1",
                "description": "Concrete blinding",
                "unit": "m²",
                "quantity": 0,
                "rate": 35000.0,
                "confidence": 0.5,
            }
        }

        data = {
            "sections": [
                {
                    "name": "C. Concrete Works",
                    "items": [
                        {
                            "item_no": "C.1",
                            "description": "Concrete blinding 50mm thick under slab",
                            "unit": "m²",
                            "quantity": 120,
                            "rate": 35000,
                            "confidence": 0.85,
                        }
                    ],
                }
            ]
        }

        result = _apply_defaults(data, default_lookup)

        item = result["sections"][0]["items"][0]
        self.assertFalse(item.get("is_fallback", False))
        self.assertIsNone(item.get("rate_source"))
        self.assertEqual(item["quantity"], 120)


class BoQWorkflowServiceReviewTest(SimpleTestCase):
    def test_approve_sets_review_and_approval_metadata(self):
        user = Mock()
        boq = Mock()
        boq.status = "review_pending"
        boq.reviewed_by = None
        boq.reviewed_at = None
        boq.approved_by = None
        boq.approved_at = None
        now = "2026-01-01T00:00:00Z"

        with patch("boq.services.workflow.timezone.now", return_value=now):
            result = BoQWorkflowService.approve(boq, user)

        self.assertEqual(result.reviewed_by, user)
        self.assertEqual(result.reviewed_at, now)
        self.assertEqual(result.approved_by, user)
        self.assertEqual(result.approved_at, now)
        boq.save.assert_called_once_with(
            update_fields=[
                "status",
                "reviewed_by",
                "reviewed_at",
                "approved_by",
                "approved_at",
                "updated_at",
            ]
        )


class BoQAPITest(SimpleTestCase):
    def test_create_view_creates_boq(self):
        project_id = "123e4567-e89b-12d3-a456-426614174000"
        project = Mock(id=project_id, name="Project Alpha")
        created_boq = Mock()
        created_boq.id = "123e4567-e89b-12d3-a456-426614174001"
        created_boq.name = "Sample BoQ"
        created_boq.status = "draft"
        created_boq.total_amount = 1000
        created_boq.project = project
        created_boq.sections = []
        created_boq.reviewed_by = None
        created_boq.approved_by = None

        request = APIRequestFactory().post(
            "/api/boq/",
            {"project_id": project_id, "name": "Sample BoQ"},
        )
        request.user = Mock(organization_id="org-123", organization=Mock(id="org-123"), role="qs")

        with patch("boq.api.views.get_object_or_404", return_value=project), patch(
            "boq.api.views.BoQ.objects.create", return_value=created_boq
        ) as create_mock:
            response = BoQListView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["id"], str(created_boq.id))
        create_mock.assert_called_once()
        self.assertEqual(create_mock.call_args.kwargs["status"], "draft")
        self.assertEqual(create_mock.call_args.kwargs["total_amount"], Decimal("0"))
        self.assertFalse(create_mock.call_args.kwargs["is_frozen"])

    def test_create_view_rejects_client_controlled_workflow_fields(self):
        request = APIRequestFactory().post(
            "/api/boq/",
            {
                "project_id": "123e4567-e89b-12d3-a456-426614174000",
                "name": "Sample BoQ",
                "status": "approved",
            },
        )
        request.user = Mock(organization_id="org-123", role="qs")

        response = BoQListView.as_view()(request)

        self.assertEqual(response.status_code, 400)

    def test_viewer_cannot_create_boq(self):
        request = APIRequestFactory().post(
            "/api/boq/",
            {
                "project_id": "123e4567-e89b-12d3-a456-426614174000",
                "name": "Sample BoQ",
            },
        )
        request.user = Mock(organization_id="org-123", role="viewer")

        response = BoQListView.as_view()(request)

        self.assertEqual(response.status_code, 403)

    def test_update_view_updates_boq(self):
        boq = Mock()
        boq.id = "123e4567-e89b-12d3-a456-426614174001"
        boq.name = "Old Name"
        boq.status = "draft"
        boq.total_amount = 1000
        boq.is_frozen = False
        boq.project_id = "123e4567-e89b-12d3-a456-426614174000"
        boq.project = Mock(id="123e4567-e89b-12d3-a456-426614174000", name="Project Alpha")
        boq.sections = []
        boq.reviewed_by = None
        boq.approved_by = None
        boq.save = Mock()

        request = APIRequestFactory().patch(
            "/api/boq/123e4567-e89b-12d3-a456-426614174001/",
            {"name": "New Name"},
        )
        request.user = Mock(organization_id="org-123", role="qs")

        queryset = Mock()
        queryset.get.return_value = boq

        with patch("boq.api.views.BoQ.objects.filter", return_value=queryset):
            response = BoQDetailView.as_view()(request, pk=str(boq.id))

        self.assertEqual(response.status_code, 200)
        boq.save.assert_called_once()
        self.assertEqual(boq.name, "New Name")

    def test_delete_view_soft_deletes_boq(self):
        boq = Mock()
        boq.id = "123e4567-e89b-12d3-a456-426614174001"
        boq.is_frozen = False
        boq.soft_delete = Mock()

        request = APIRequestFactory().delete("/api/boq/123e4567-e89b-12d3-a456-426614174001/")
        request.user = Mock(organization_id="org-123", role="qs")

        queryset = Mock()
        queryset.get.return_value = boq

        with patch("boq.api.views.BoQ.objects.filter", return_value=queryset):
            response = BoQDetailView.as_view()(request, pk=str(boq.id))

        self.assertEqual(response.status_code, 204)
        boq.soft_delete.assert_called_once_with()

    def test_list_view_filters_by_organization_and_project(self):
        project_id = "123e4567-e89b-12d3-a456-426614174000"
        boq = Mock()
        boq.id = "123e4567-e89b-12d3-a456-426614174001"
        boq.name = "Sample BoQ"
        boq.status = "draft"
        boq.total_amount = 1000
        boq.ai_confidence_score = 0.8
        boq.ai_model = "gpt-4.1"
        boq.generation_time = 2.5
        boq.validation_summary = {}
        boq.reviewed_by = None
        boq.reviewed_at = None
        boq.approved_by = None
        boq.approved_at = None
        boq.rejection_reason = None
        boq.is_frozen = False
        boq.updated_at = "2026-01-01T00:00:00Z"
        boq.project_id = project_id
        boq.project = Mock(id=project_id, name="Project Alpha")
        boq.sections = []

        request = APIRequestFactory().get(f"/api/boq/?project_id={project_id}")
        request.user = Mock(organization_id="org-123", role="qs")

        with patch("boq.api.views.BoQ.objects.filter", return_value=[boq]) as filter_mock:
            response = BoQListView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["results"][0]["id"], str(boq.id))
        filter_mock.assert_called_once()

    def test_detail_view_returns_single_boq(self):
        boq = Mock()
        boq.id = "123e4567-e89b-12d3-a456-426614174001"
        boq.name = "Sample BoQ"
        boq.status = "review_pending"
        boq.total_amount = 2000
        boq.ai_confidence_score = 0.9
        boq.ai_model = "gpt-4.1"
        boq.generation_time = 3.2
        boq.validation_summary = {}
        boq.reviewed_by = None
        boq.reviewed_at = None
        boq.approved_by = None
        boq.approved_at = None
        boq.rejection_reason = None
        boq.is_frozen = False
        boq.updated_at = "2026-01-01T00:00:00Z"
        boq.project_id = "123e4567-e89b-12d3-a456-426614174000"
        boq.project = Mock(id="123e4567-e89b-12d3-a456-426614174000", name="Project Alpha")
        boq.sections = []

        request = APIRequestFactory().get("/api/boq/123e4567-e89b-12d3-a456-426614174001/")
        request.user = Mock(organization_id="org-123", role="qs")

        queryset = Mock()
        queryset.get.return_value = boq

        with patch("boq.api.views.BoQ.objects.filter", return_value=queryset):
            response = BoQDetailView.as_view()(request, pk=str(boq.id))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], str(boq.id))


class BoQItemReviewWorkflowTest(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="BoQ Review Org", type="firm")
        self.user = User.objects.create_user(
            email="reviewer@example.com",
            organization=self.organization,
            password="strong-pass-123",
        )
        self.token = set_current_org(self.organization)
        self.project = Project.objects.create(
            organization=self.organization,
            created_by=self.user,
            name="Inspection project",
        )
        self.boq = BoQ.objects.create(
            organization=self.organization,
            project=self.project,
            name="Inspection BoQ",
            status="draft",
            total_amount=1000,
        )
        self.section = BoQSection.objects.create(
            organization=self.organization,
            boq=self.boq,
            name="Substructure",
            order=1,
        )
        self.item = BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no="1",
            description="Excavation",
            unit="m3",
            quantity=10,
            rate=100,
            amount=1000,
            confidence_score=0.9,
        )

    def tearDown(self):
        reset_current_org(self.token)

    def test_submit_for_review_sets_all_items_pending_review(self):
        BoQWorkflowService.submit_for_review(self.boq)
        self.item.refresh_from_db()
        self.assertEqual(self.item.review_status, BoQItemReviewStatus.PENDING_REVIEW)

    def test_approve_item_updates_metadata_and_audit_trail(self):
        self.item.review_status = BoQItemReviewStatus.PENDING_REVIEW
        self.item.save(update_fields=["review_status"])

        approved = BoQWorkflowService.approve_item(self.item, self.user)

        self.assertEqual(approved.review_status, BoQItemReviewStatus.APPROVED)
        self.assertEqual(approved.reviewed_by, self.user)
        self.assertTrue(approved.audit_trail)
        self.assertEqual(approved.audit_trail[-1]["action"], "approved")

    def test_patch_item_edit_reopens_review(self):
        self.item.review_status = BoQItemReviewStatus.APPROVED
        self.item.save(update_fields=["review_status"])

        request = APIRequestFactory().patch(
            "/api/boq/item-review/",
            {"description": "Revised excavation", "quantity": "12"},
        )
        request.user = self.user

        response = BoQItemDetailView.as_view()(
            request,
            boq_id=str(self.boq.id),
            section_id=str(self.section.id),
            item_id=str(self.item.id),
        )

        self.item.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.item.review_status, BoQItemReviewStatus.NEEDS_REVISION)
        self.assertEqual(self.item.last_edited_by, self.user)
        self.assertIn("Revised excavation", self.item.description)


class BoQItemFallbackFieldsTest(TestCase):
    """Tests that BoQItem persists is_fallback and rate_source."""

    def setUp(self):
        self.organization = Organization.objects.create(name="Fallback Org", type="firm")
        self.user = User.objects.create_user(
            email="fallback@example.com",
            organization=self.organization,
            password="strong-pass-123",
        )
        self.token = set_current_org(self.organization)
        self.project = Project.objects.create(
            organization=self.organization,
            created_by=self.user,
            name="Fallback project",
        )
        self.boq = BoQ.objects.create(
            organization=self.organization,
            project=self.project,
            name="Fallback BoQ",
            status="draft",
            total_amount=0,
        )
        self.section = BoQSection.objects.create(
            organization=self.organization,
            boq=self.boq,
            name="Concrete Works",
            order=1,
        )

    def tearDown(self):
        reset_current_org(self.token)

    def test_item_persists_is_fallback_and_rate_source(self):
        item = BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no="C.1",
            description="Concrete blinding",
            unit="m²",
            quantity=Decimal("1.0"),
            rate=Decimal("35000.0"),
            amount=Decimal("35000.0"),
            confidence_score=0.3,
            is_fallback=True,
            rate_source="measurement_context_yaml",
        )
        item.refresh_from_db()
        self.assertTrue(item.is_fallback)
        self.assertEqual(item.rate_source, "measurement_context_yaml")

    def test_item_defaults_is_fallback_false_and_rate_source_none(self):
        item = BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no="C.1",
            description="Concrete blinding",
            unit="m²",
            quantity=Decimal("120"),
            rate=Decimal("35000.0"),
            amount=Decimal("4200000.0"),
            confidence_score=0.85,
        )
        item.refresh_from_db()
        self.assertFalse(item.is_fallback)
        self.assertIsNone(item.rate_source)


class BoQSectionItemAPITest(SimpleTestCase):
    def test_create_section_view_creates_section(self):
        boq = Mock()
        boq.id = "123e4567-e89b-12d3-a456-426614174010"
        boq.is_frozen = False

        section = Mock()
        section.id = "123e4567-e89b-12d3-a456-426614174011"
        section.name = "Substructure"
        section.order = 1
        section.items = []

        request = APIRequestFactory().post(
            "/api/boq/123e4567-e89b-12d3-a456-426614174010/sections/",
            {"name": "Substructure", "order": 1},
        )
        request.user = Mock(organization_id="org-123", role="qs")

        queryset = Mock()
        queryset.get.return_value = boq

        with (
            patch("boq.api.views.get_tenant_queryset", return_value=queryset),
            patch("boq.api.views.BoQSection.objects.create", return_value=section) as create_mock,
        ):
            response = BoQSectionListView.as_view()(request, boq_id=str(boq.id))

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["name"], "Substructure")
        create_mock.assert_called_once()

    def test_create_item_view_creates_item(self):
        boq = Mock()
        boq.id = "123e4567-e89b-12d3-a456-426614174010"
        boq.is_frozen = False

        section = Mock()
        section.id = "123e4567-e89b-12d3-a456-426614174011"
        section.boq = boq
        section.name = "Substructure"
        section.order = 1

        item = Mock()
        item.id = "123e4567-e89b-12d3-a456-426614174012"
        item.item_no = "1"
        item.description = "Excavation"
        item.unit = "m3"
        item.quantity = "10"
        item.rate = "200"
        item.amount = "2000"
        item.confidence_score = 0.9
        item.source_reference = "pdf:1"
        item.is_ai_generated = True
        item.last_edited_at = None

        request = APIRequestFactory().post(
            "/api/boq/123e4567-e89b-12d3-a456-426614174010/sections/123e4567-e89b-12d3-a456-426614174011/items/",
            {
                "item_no": "1",
                "description": "Excavation",
                "unit": "m3",
                "quantity": "10",
                "rate": "200",
                "source_reference": "pdf:1",
            },
        )
        request.user = Mock(organization_id="org-123", role="qs")

        section_queryset = Mock()
        section_queryset.get.return_value = section

        with (
            patch("boq.api.views.get_tenant_queryset", side_effect=[Mock(get=Mock(return_value=boq)), section_queryset]),
            patch("boq.api.views.BoQItem.objects.create", return_value=item) as create_mock,
        ):
            response = BoQItemListView.as_view()(request, boq_id=str(boq.id), section_id=str(section.id))

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["description"], "Excavation")
        create_mock.assert_called_once()

    def test_update_item_view_updates_item(self):
        boq = Mock()
        boq.id = "123e4567-e89b-12d3-a456-426614174010"
        boq.is_frozen = False

        section = Mock()
        section.id = "123e4567-e89b-12d3-a456-426614174011"
        section.boq = boq

        item = Mock()
        item.id = "123e4567-e89b-12d3-a456-426614174012"
        item.section = section
        item.description = "Excavation"
        item.quantity = "10"
        item.rate = "200"
        item.amount = "2000"
        item.save = Mock()

        request = APIRequestFactory().patch(
            "/api/boq/123e4567-e89b-12d3-a456-426614174010/sections/123e4567-e89b-12d3-a456-426614174011/items/123e4567-e89b-12d3-a456-426614174012/",
            {"description": "Concrete", "quantity": "12"},
        )
        request.user = Mock(organization_id="org-123", role="qs")

        item_queryset = Mock()
        item_queryset.get.return_value = item

        with (
            patch("boq.api.views.get_tenant_queryset", side_effect=[Mock(get=Mock(return_value=boq)), Mock(get=Mock(return_value=section)), item_queryset]),
        ):
            response = BoQItemDetailView.as_view()(request, boq_id=str(boq.id), section_id=str(section.id), item_id=str(item.id))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(item.description, "Concrete")
        item.save.assert_called_once()


class BoQTotalAmountRecalculationTest(TestCase):
    """
    Regression tests: editing/deleting BoQ line items through the API must keep
    ``BoQ.total_amount`` in sync (it used to go stale).
    """

    def setUp(self):
        self.organization = Organization.objects.create(name="Total Org", type="firm")
        self.user = User.objects.create_user(
            email="total@example.com",
            organization=self.organization,
            password="strong-pass-123",
        )
        self.token = set_current_org(self.organization)
        self.project = Project.objects.create(
            organization=self.organization,
            created_by=self.user,
            name="Total project",
        )
        self.boq = BoQ.objects.create(
            organization=self.organization,
            project=self.project,
            name="Estimate",
            status="draft",
            total_amount=Decimal("0"),
        )
        self.section = BoQSection.objects.create(
            organization=self.organization,
            boq=self.boq,
            name="Substructure",
            order=1,
        )

    def tearDown(self):
        reset_current_org(self.token)

    def _add_item(self, item_no, qty, rate):
        return BoQItem.objects.create(
            organization=self.organization,
            section=self.section,
            item_no=item_no,
            description=f"Item {item_no}",
            unit="m3",
            quantity=Decimal(str(qty)),
            rate=Decimal(str(rate)),
            amount=Decimal(str(qty)) * Decimal(str(rate)),
        )

    def test_model_recalculate_total_sums_active_items(self):
        self._add_item("A1", 10, 50)   # 500
        self._add_item("A2", 4, 100)   # 400
        total = self.boq.recalculate_total()
        self.boq.refresh_from_db()
        self.assertEqual(total, Decimal("900"))
        self.assertEqual(self.boq.total_amount, Decimal("900"))

    def test_recalculate_total_excludes_soft_deleted_items(self):
        item = self._add_item("A1", 10, 50)  # 500
        self.boq.recalculate_total()
        item.soft_delete()
        total = self.boq.recalculate_total()
        self.boq.refresh_from_db()
        self.assertEqual(total, Decimal("0"))
        self.assertEqual(self.boq.total_amount, Decimal("0"))

    def test_api_item_patch_updates_total(self):
        item = self._add_item("A1", 10, 50)  # 500
        self.boq.recalculate_total()

        factory = APIRequestFactory()
        request = factory.patch(
            f"/api/boq/{self.boq.id}/sections/{self.section.id}/items/{item.id}/",
            {"quantity": "20"},
            format="json",
        )
        request.user = self.user

        response = BoQItemDetailView.as_view()(
            request,
            boq_id=str(self.boq.id),
            section_id=str(self.section.id),
            item_id=str(item.id),
        )
        self.assertEqual(response.status_code, 200)

        self.boq.refresh_from_db()
        # quantity changed 10 -> 20, so amount 500 -> 1000.
        self.assertEqual(self.boq.total_amount, Decimal("1000"))

    def test_api_item_delete_updates_total(self):
        item = self._add_item("A1", 10, 50)  # 500
        self._add_item("A2", 2, 25)          # 50
        self.boq.recalculate_total()
        self.assertEqual(self.boq.total_amount, Decimal("550"))

        factory = APIRequestFactory()
        request = factory.delete(
            f"/api/boq/{self.boq.id}/sections/{self.section.id}/items/{item.id}/"
        )
        request.user = self.user

        response = BoQItemDetailView.as_view()(
            request,
            boq_id=str(self.boq.id),
            section_id=str(self.section.id),
            item_id=str(item.id),
        )
        self.assertEqual(response.status_code, 204)

        self.boq.refresh_from_db()
        self.assertEqual(self.boq.total_amount, Decimal("50"))
