from types import SimpleNamespace
from unittest.mock import Mock, patch
from datetime import date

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
from boq.services.ai_generator import (
    AIContextLengthError,
    AIResponseFormatError,
    BoQAIGenerator,
)
from boq.services.drawing_vision_extractor import (
    DrawingVisionExtractor,
)
from boq.services.validators.pydantic_validator import PydanticValidator
from boq.services.validators.rate_build_up import validate_rate_build_up
from boq.services.validators.business_validator import BusinessValidator
from boq.services.workflow import BoQWorkflowService
from core.tenant import reset_current_org, set_current_org
from projects.models import Project
from users.models import Organization, User


class OpenAISettingsConfigurationTest(SimpleTestCase):
    def test_openai_settings_are_exposed_to_django(self):
        self.assertTrue(hasattr(settings, "OPENAI_API_KEY"))
        self.assertTrue(settings.OPENAI_API_KEY)
        self.assertEqual(settings.OPENAI_MODEL, "gpt-4.1")


class DrawingVisionResponseTests(SimpleTestCase):
    def _response(self, content):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    def test_empty_json_is_retried_once_then_single_region_is_normalized(self):
        client = Mock()
        client.chat.completions.create.side_effect = [
            self._response("{}"),
            self._response('{"dimensions": [], "clarifications": []}'),
        ]

        regions = DrawingVisionExtractor._extract_regions(
            client,
            "vision-model",
            [("upper-left", b"png-data")],
            filename="plan.pdf",
            page_number=4,
        )

        self.assertEqual(regions[0]["region"], "upper-left")
        self.assertEqual(regions[0]["dimensions"], [])
        self.assertEqual(client.chat.completions.create.call_count, 2)

    def test_empty_multi_region_response_is_split_into_single_crop_requests(self):
        client = Mock()
        client.chat.completions.create.side_effect = [
            self._response("{}"),
            self._response('{"dimensions": []}'),
            self._response('{"dimensions": []}'),
        ]

        regions = DrawingVisionExtractor._extract_regions(
            client,
            "vision-model",
            [("upper-left", b"one"), ("upper-right", b"two")],
            filename="plan.pdf",
            page_number=4,
        )

        self.assertEqual([region["region"] for region in regions], ["upper-left", "upper-right"])
        self.assertEqual(client.chat.completions.create.call_count, 3)

    def test_non_object_multi_region_response_is_also_split(self):
        client = Mock()
        client.chat.completions.create.side_effect = [
            self._response("[]"),
            self._response('{"dimensions": []}'),
            self._response('{"dimensions": []}'),
        ]

        regions = DrawingVisionExtractor._extract_regions(
            client,
            "vision-model",
            [("upper-left", b"one"), ("upper-right", b"two")],
            filename="plan.pdf",
            page_number=1,
        )

        self.assertEqual([region["region"] for region in regions], ["upper-left", "upper-right"])
        self.assertEqual(client.chat.completions.create.call_count, 3)

    def test_region_keyed_json_is_normalized(self):
        client = Mock()
        client.chat.completions.create.return_value = self._response(
            '{"regions": {"upper-left": {"dimensions": []}, '
            '"upper-right": {"dimensions": []}}}'
        )

        regions = DrawingVisionExtractor._extract_regions(
            client,
            "vision-model",
            [("upper-left", b"one"), ("upper-right", b"two")],
            filename="plan.pdf",
            page_number=1,
        )

        self.assertEqual([value["region"] for value in regions], ["upper-left", "upper-right"])

    def test_symbol_observations_are_preserved_with_region_evidence(self):
        client = Mock()
        client.chat.completions.create.return_value = self._response(
            '{"region":"upper-left","symbol_observations":['
            '{"kind":"plan_occurrence","category":"electrical",'
            '"mark":"L1","description":"ceiling light point",'
            '"location":"living room","count":3,'
            '"count_basis":"three visible plan symbols","confidence":0.9}]}'
        )

        regions = DrawingVisionExtractor._extract_regions(
            client,
            "vision-model",
            [("upper-left", b"plan")],
            filename="electrical.pdf",
            page_number=18,
        )

        observation = regions[0]["symbol_observations"][0]
        self.assertEqual(observation["kind"], "plan_occurrence")
        self.assertEqual(observation["category"], "electrical")
        self.assertEqual(observation["count"], 3)


class RateBuildUpValidationTests(SimpleTestCase):
    def test_reconciled_rate_build_up_is_accepted(self):
        explanation = {
            "currency": "NGN",
            "location": "Nigeria",
            "pricing_date": "2026-12-21",
            "components": [{"name": "Materials", "amount_per_unit": "100.00", "basis": "AI estimate"}],
            "direct_subtotal": "100.00",
            "overheads_and_profit": "15.00",
            "taxes": "0.00",
            "total_rate": "115.00",
            "confidence": 0.5,
            "assumptions": [],
            "evidence_note": "AI estimate; no live source supplied.",
            "external_sources": [],
        }

        self.assertTrue(validate_rate_build_up(explanation, Decimal("115.00")))

    def test_rate_build_up_that_does_not_match_item_rate_is_rejected(self):
        explanation = {
            "currency": "NGN",
            "location": "Nigeria",
            "pricing_date": "2026-12-21",
            "components": [{"name": "Materials", "amount_per_unit": "100.00", "basis": "AI estimate"}],
            "direct_subtotal": "100.00",
            "overheads_and_profit": "15.00",
            "taxes": "0.00",
            "total_rate": "115.00",
            "confidence": 0.5,
            "assumptions": [],
            "evidence_note": "AI estimate; no live source supplied.",
            "external_sources": [],
        }

        with self.assertRaisesRegex(ValueError, "does not equal the BoQ item rate"):
            validate_rate_build_up(explanation, Decimal("120.00"))

    def test_common_besmm_unit_spellings_do_not_trigger_unit_warning(self):
        data = {
            "sections": [
                {
                    "name": "Concrete work",
                    "items": [
                        {
                            "item_no": "A1",
                            "description": "Concrete work measured by supported dimensions",
                            "unit": "m3",
                            "quantity_calculation": "1",
                            "quantity": 1,
                            "rate": 115,
                            "rate_explanation": {
                                "currency": "NGN",
                                "location": "Nigeria",
                                "pricing_date": date.today().isoformat(),
                                "components": [
                                    {"name": "Materials", "amount_per_unit": "100.00", "basis": "AI estimate"}
                                ],
                                "direct_subtotal": "100.00",
                                "overheads_and_profit": "15.00",
                                "taxes": "0.00",
                                "total_rate": "115.00",
                                "confidence": 0.5,
                                "assumptions": [],
                                "evidence_note": "AI estimate; no live source supplied.",
                                "external_sources": [],
                            },
                            "confidence": 0.8,
                        }
                    ],
                }
            ],
            "clarifications": [],
        }

        report = BusinessValidator.validate(PydanticValidator.validate(data))

        self.assertFalse(any("uncommon unit" in warning for warning in report.warnings))


class BoQAIGeneratorPromptTests(SimpleTestCase):
    def test_large_source_is_sent_in_multiple_ai_requests_and_merged(self):
        generator = object.__new__(BoQAIGenerator)
        generator.MAX_SOURCE_CHARS_PER_REQUEST = 8
        calls = []

        def generate_single(source):
            calls.append(source.split("\n\n", 1)[-1])
            return {
                "sections": [
                    {
                        "name": "Concrete work",
                        "items": [
                            {
                                "item_no": "A.1",
                                "description": f"Concrete item {len(calls)}",
                                "unit": "m3",
                                "quantity_calculation": "2 * 3",
                            }
                        ],
                    }
                ],
                "clarifications": [],
            }

        generator._generate_single = generate_single
        result = generator.generate("first line\nsecond line\nthird line")

        self.assertGreater(len(calls), 1)
        self.assertEqual("".join(calls), "first line\nsecond line\nthird line")
        self.assertEqual(len(result["sections"]), 1)
        self.assertEqual(len(result["sections"][0]["items"]), len(calls))
        self.assertEqual(
            [item["item_no"] for item in result["sections"][0]["items"]],
            [f"A.{index}" for index in range(1, len(calls) + 1)],
        )

    def test_context_error_recursively_splits_source_and_combines_results(self):
        generator = object.__new__(BoQAIGenerator)
        generator.MAX_SOURCE_CHARS_PER_REQUEST = 100
        generator.MAX_CONTEXT_SPLIT_DEPTH = 4
        calls = []

        def generate_single(source):
            calls.append(source)
            if len(source) > 4:
                raise AIContextLengthError("context too large")
            return {"sections": [], "clarifications": []}

        generator._generate_single = generate_single
        result = generator._generate_with_context_splitting("abcdefgh", depth=0)

        self.assertGreater(len(calls), 1)
        self.assertEqual("".join(calls[1:]), "abcdefgh")
        self.assertEqual(result, {"sections": [], "clarifications": []})

    def test_provider_json_format_error_recursively_splits_source(self):
        generator = object.__new__(BoQAIGenerator)
        generator.MAX_CONTEXT_SPLIT_DEPTH = 4
        calls = []

        def generate_single(source):
            calls.append(source)
            if len(source) > 4:
                raise AIResponseFormatError("invalid provider JSON")
            return {"sections": [], "clarifications": []}

        generator._generate_single = generate_single
        result = generator._generate_with_context_splitting("abcdefgh", depth=0)

        self.assertGreater(len(calls), 1)
        self.assertEqual("".join(calls[1:]), "abcdefgh")
        self.assertEqual(result, {"sections": [], "clarifications": []})

    def test_invalid_ai_evidence_ids_are_dropped_and_unmeasured_items_become_clarifications(self):
        generator = object.__new__(BoQAIGenerator)
        generator.client = Mock()
        generator.model = "test-model"
        generator.client.chat.completions.create.return_value = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=(
                            '{"sections":[{"name":"Masonry","items":['
                            '{"item_no":"A.1","description":"Measured blockwork",'
                            '"unit":"m2","quantity_calculation":"2 * 3",'
                            '"quantity":6,"rate":400,"source_evidence_ids":['
                            '"c94c737d-6957-4cf3-8c2b-2b2b5502390c0"]},'
                            '{"item_no":"A.2","description":"Unmeasured blockwork",'
                            '"unit":"m2","quantity_calculation":"unknown",'
                            '"quantity":null,"rate":400,"source_reference":"Plan A1",'
                            '"source_evidence_ids":["c94c737d-6957-4cf3-8c2b-2b2b5502390c0"]}'
                            ']}],"clarifications":[]}'
                        )
                    ),
                    finish_reason="stop",
                )
            ]
        )

        result = generator.generate("drawing text")

        self.assertEqual(len(result["sections"][0]["items"]), 1)
        self.assertEqual(result["sections"][0]["items"][0]["source_evidence_ids"], [])
        self.assertEqual(len(result["clarifications"]), 1)
        self.assertIn("supported positive quantity", result["clarifications"][0]["question"])
        self.assertEqual(result["clarifications"][0]["source_evidence_ids"], [])

    def test_prompt_escapes_json_braces_and_uses_current_pricing_date(self):
        generator = object.__new__(BoQAIGenerator)
        generator.client = Mock()
        generator.model = "test-model"
        generator.client.chat.completions.create.return_value = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"sections": []}'),
                    finish_reason="stop",
                )
            ]
        )

        generator.generate("drawing text")

        prompt = generator.client.chat.completions.create.call_args.kwargs["messages"][0]["content"]
        self.assertIn(f'"pricing_date":"{date.today().isoformat()}"', prompt)
        self.assertIn('{\n    "sections":[', prompt)
        self.assertNotIn("{{", prompt)

    def test_normalizes_singular_clarification_evidence_id(self):
        generator = object.__new__(BoQAIGenerator)
        generator.client = Mock()
        generator.model = "test-model"
        generator.client.chat.completions.create.return_value = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=(
                            '{"sections": [], "clarifications": '
                            '[{"question":"Confirm depth",'
                            '"source_evidence_id":"c94c737d-6957-4cf3-8c2b-2b2b5502390c"}]}'
                        )
                    ),
                    finish_reason="stop",
                )
            ]
        )

        result = generator.generate("drawing text")

        self.assertEqual(
            result["clarifications"][0]["source_evidence_ids"],
            ["c94c737d-6957-4cf3-8c2b-2b2b5502390c"],
        )

    def test_reconciles_quantity_and_rate_from_ai_supplied_build_ups(self):
        generator = object.__new__(BoQAIGenerator)
        generator.client = Mock()
        generator.model = "test-model"
        generator.client.chat.completions.create.return_value = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=(
                            '{"sections":[{"name":"Concrete","items":['
                            '{"item_no":"A1","description":"Concrete work",'
                            '"unit":"m3","quantity_calculation":"2 * 3",'
                            '"quantity":0,"rate":0,"confidence":0.5,'
                            '"rate_explanation":{"currency":"NGN",'
                            '"components":[{"name":"Materials",'
                            '"amount_per_unit":100,"basis":"AI estimate"}],'
                            '"direct_subtotal":200,"overheads_and_profit":10,'
                            '"taxes":0,"total_rate":210}}]}],"clarifications":[]}'
                        )
                    ),
                    finish_reason="stop",
                )
            ]
        )

        result = generator.generate("drawing text")
        item = result["sections"][0]["items"][0]

        self.assertEqual(item["quantity"], 6.0)
        self.assertEqual(item["rate"], 110.0)
        self.assertEqual(item["rate_explanation"]["direct_subtotal"], "100.00")
        self.assertEqual(item["rate_explanation"]["total_rate"], "110.00")


class BoQGenerationServiceTest(SimpleTestCase):
    def test_generation_time_is_calculated_after_boq_persistence(self):
        project = Mock()
        project.id = "project-id"
        user = Mock()
        boq = Mock()
        validated_schema = Mock()
        validated_schema.model_dump.return_value = {"sections": []}
        validated_schema.sections = []
        validated_schema.clarifications = []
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

    def test_business_validation_failure_gets_one_targeted_ai_correction(self):
        project = Mock(id="project-id")
        user = Mock()
        boq = Mock()
        schema = Mock()
        schema.sections = []
        schema.clarifications = []
        schema.model_dump.return_value = {"sections": [], "clarifications": []}
        reports = [
            SimpleNamespace(valid=False, errors=["quantity arithmetic must reconcile"], warnings=[]),
            SimpleNamespace(valid=True, errors=[], warnings=[]),
        ]

        with (
            patch("boq.services.generation_service.BoQAIGenerator") as generator_class,
            patch(
                "boq.services.generation_service.PydanticValidator.validate",
                return_value=schema,
            ),
            patch(
                "boq.services.generation_service.BusinessValidator.validate",
                side_effect=reports,
            ),
            patch(
                "boq.services.generation_service.ConfidenceService.assess",
                return_value=SimpleNamespace(overall_score=80.0),
            ),
            patch(
                "boq.services.generation_service.build_boq_from_engine",
                return_value=boq,
            ),
        ):
            generator_class.return_value.generate.return_value = {
                "sections": [],
                "clarifications": [],
            }

            result = BoQGenerationService.generate(
                text="source text",
                project=project,
                user=user,
            )

        self.assertTrue(result.validation_report.valid)
        self.assertEqual(generator_class.return_value.generate.call_count, 2)
        self.assertIn(
            "quantity arithmetic must reconcile",
            generator_class.return_value.generate.call_args.args[0],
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
            raw_ai_json={"clarifications": []},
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
    def test_ai_item_schema_rejects_fallback_and_unknown_fields(self):
        # Strict AI: fallback metadata fields are not part of the schema and
        # must be rejected (extra="forbid"), as must any unknown field.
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
                        }
                    ],
                }
            ]
        }

        schema = PydanticValidator.validate(data)
        item = schema.sections[0].items[0]
        self.assertEqual(item.item_no, "1.1")
        self.assertEqual(item.rate, 100)

        # Fallback metadata is not accepted.
        data["sections"][0]["items"][0]["is_fallback"] = True
        with self.assertRaises(ValidationError):
            PydanticValidator.validate(data)

        data["sections"][0]["items"][0].pop("is_fallback")
        data["sections"][0]["items"][0]["rate_source"] = "rate_library_csv"
        with self.assertRaises(ValidationError):
            PydanticValidator.validate(data)

        # Any unknown field is rejected.
        data["sections"][0]["items"][0].pop("rate_source")
        data["sections"][0]["items"][0]["unexpected"] = True
        with self.assertRaises(ValidationError):
            PydanticValidator.validate(data)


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
