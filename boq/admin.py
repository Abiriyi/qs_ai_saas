# boq/admin.py
from django.contrib import admin

from boq.models import (
    BoQ,
    BoQClarification,
    BoQEvaluationRun,
    BoQItem,
    BoQSection,
    DrawingEvidence,
)
from core.admin import TenantAdmin


class BoQSectionInline(admin.TabularInline):
    model = BoQSection
    extra = 0
    fields = ("name", "order")


@admin.register(BoQ)
class BoQAdmin(TenantAdmin):
    list_display = (
        "name",
        "project",
        "status",
        "total_amount",
        "ai_confidence_score",
        "is_frozen",
        "updated_at",
    )
    list_filter = ("status", "is_frozen")
    search_fields = ("name", "project__name")
    list_select_related = ("project",)
    inlines = [BoQSectionInline]
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(BoQSection)
class BoQSectionAdmin(TenantAdmin):
    list_display = ("name", "boq", "order")
    list_filter = ("boq",)
    search_fields = ("name", "boq__name")
    list_select_related = ("boq",)


@admin.register(BoQItem)
class BoQItemAdmin(TenantAdmin):
    list_display = (
        "item_no",
        "description",
        "section",
        "unit",
        "quantity",
        "rate",
        "amount",
        "review_status",
    )
    list_filter = ("review_status", "unit", "is_ai_generated")
    search_fields = ("item_no", "description", "section__name")
    list_select_related = ("section",)


@admin.register(BoQClarification)
class BoQClarificationAdmin(TenantAdmin):
    list_display = ("question", "boq", "status", "answered_by", "updated_at")
    list_filter = ("status",)
    search_fields = ("question", "work_scope", "source_reference", "response")
    list_select_related = ("boq", "answered_by")
    readonly_fields = (
        "id",
        "response_history",
        "resolution_item_ids",
        "created_at",
        "updated_at",
    )


@admin.register(DrawingEvidence)
class DrawingEvidenceAdmin(TenantAdmin):
    list_display = ("document", "page_number", "region", "ai_model", "updated_at")
    list_filter = ("ai_model",)
    search_fields = ("document__original_filename", "region")
    list_select_related = ("document",)
    readonly_fields = ("id", "image", "extracted_data", "created_at", "updated_at")


@admin.register(BoQEvaluationRun)
class BoQEvaluationRunAdmin(TenantAdmin):
    list_display = ("candidate_boq", "reference_boq", "match_threshold", "created_at")
    list_select_related = ("candidate_boq", "reference_boq", "created_by")
    readonly_fields = (
        "id",
        "metrics",
        "match_details",
        "created_at",
        "updated_at",
    )

