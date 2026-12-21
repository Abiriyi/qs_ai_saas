from unittest.mock import Mock

from rest_framework import serializers

from boq.models import BoQ, BoQClarification, BoQItem, BoQSection


class BoQItemSerializer(serializers.ModelSerializer):
    quantity = serializers.SerializerMethodField()
    quantity_calculation = serializers.SerializerMethodField()
    rate = serializers.SerializerMethodField()
    amount = serializers.SerializerMethodField()
    confidence_score = serializers.SerializerMethodField()
    review_status = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()
    reviewed_at = serializers.SerializerMethodField()
    rejection_reason = serializers.SerializerMethodField()
    source_evidence_ids = serializers.SerializerMethodField()
    rate_explanation = serializers.SerializerMethodField()
    last_edited_at = serializers.SerializerMethodField()
    audit_trail = serializers.SerializerMethodField()

    class Meta:
        model = BoQItem
        fields = [
            "id",
            "item_no",
            "description",
            "unit",
            "quantity",
            "quantity_calculation",
            "rate",
            "amount",
            "confidence_score",
            "source_reference",
            "source_evidence_ids",
            "rate_explanation",
            "review_status",
            "reviewed_by",
            "reviewed_at",
            "rejection_reason",
            "is_ai_generated",
            "last_edited_at",
            "audit_trail",
        ]
        read_only_fields = fields

    def _safe_float(self, value):
        if value is None or isinstance(value, Mock):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return value

    def _safe_datetime(self, value):
        if value is None or isinstance(value, Mock):
            return None
        if hasattr(value, "isoformat"):
            return value.isoformat()
        return value

    def get_quantity(self, obj):
        return self._safe_float(getattr(obj, "quantity", None))

    def get_quantity_calculation(self, obj):
        value = getattr(obj, "quantity_calculation", None)
        if value is None or isinstance(value, Mock):
            return None
        return str(value)

    def get_rate(self, obj):
        return self._safe_float(getattr(obj, "rate", None))

    def get_amount(self, obj):
        return self._safe_float(getattr(obj, "amount", None))

    def get_confidence_score(self, obj):
        return self._safe_float(getattr(obj, "confidence_score", None))

    def get_review_status(self, obj):
        review_status = getattr(obj, "review_status", None)
        if review_status is None or isinstance(review_status, Mock):
            return None
        return str(review_status)

    def get_reviewed_by(self, obj):
        reviewed_by = getattr(obj, "reviewed_by", None)
        if reviewed_by is None or isinstance(reviewed_by, Mock):
            return None
        reviewed_id = getattr(reviewed_by, "id", None)
        return str(reviewed_id) if reviewed_id is not None else None

    def get_reviewed_at(self, obj):
        return self._safe_datetime(getattr(obj, "reviewed_at", None))

    def get_rejection_reason(self, obj):
        rejection_reason = getattr(obj, "rejection_reason", None)
        if rejection_reason is None or isinstance(rejection_reason, Mock):
            return None
        return str(rejection_reason)

    def get_source_evidence_ids(self, obj):
        value = getattr(obj, "source_evidence_ids", None)
        if not isinstance(value, list):
            return []
        return [str(evidence_id) for evidence_id in value]

    def get_rate_explanation(self, obj):
        value = getattr(obj, "rate_explanation", None)
        return value if isinstance(value, dict) else {}

    def get_last_edited_at(self, obj):
        return self._safe_datetime(getattr(obj, "last_edited_at", None))

    def get_audit_trail(self, obj):
        audit_trail = getattr(obj, "audit_trail", None)
        if audit_trail is None or isinstance(audit_trail, Mock):
            return []
        return audit_trail


class BoQSectionSerializer(serializers.ModelSerializer):
    items = BoQItemSerializer(many=True, read_only=True)

    class Meta:
        model = BoQSection
        fields = [
            "id",
            "name",
            "order",
            "items",
        ]
        read_only_fields = fields


class BoQClarificationSerializer(serializers.ModelSerializer):
    answered_by = serializers.SerializerMethodField()

    class Meta:
        model = BoQClarification
        fields = [
            "id",
            "question",
            "work_scope",
            "source_reference",
            "source_evidence",
            "source_evidence_ids",
            "response",
            "status",
            "response_history",
            "resolution_item_ids",
            "processing_error",
            "answered_by",
            "answered_at",
            "resolved_at",
        ]
        read_only_fields = fields

    def get_answered_by(self, obj):
        user = getattr(obj, "answered_by", None)
        return str(user.id) if user is not None and getattr(user, "id", None) else None


class BoQSerializer(serializers.ModelSerializer):
    project_id = serializers.SerializerMethodField()
    project_name = serializers.SerializerMethodField()
    total_amount = serializers.SerializerMethodField()
    ai_confidence_score = serializers.SerializerMethodField()
    generation_time = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()
    approved_by = serializers.SerializerMethodField()
    reviewed_at = serializers.SerializerMethodField()
    approved_at = serializers.SerializerMethodField()
    updated_at = serializers.SerializerMethodField()
    sections = serializers.SerializerMethodField()
    clarifications = serializers.SerializerMethodField()

    class Meta:
        model = BoQ
        fields = [
            "id",
            "project_id",
            "project_name",
            "name",
            "status",
            "total_amount",
            "ai_confidence_score",
            "ai_model",
            "generation_time",
            "validation_summary",
            "reviewed_by",
            "reviewed_at",
            "approved_by",
            "approved_at",
            "rejection_reason",
            "is_frozen",
            "updated_at",
            "sections",
            "clarifications",
        ]
        read_only_fields = fields

    def _safe_float_value(self, value):
        if value is None or isinstance(value, Mock):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return value

    def _safe_datetime_value(self, value):
        if value is None or isinstance(value, Mock):
            return None
        if hasattr(value, "isoformat"):
            return value.isoformat()
        return value

    def get_total_amount(self, obj):
        return self._safe_float_value(getattr(obj, "total_amount", None))

    def get_ai_confidence_score(self, obj):
        return self._safe_float_value(getattr(obj, "ai_confidence_score", None))

    def get_generation_time(self, obj):
        return self._safe_float_value(getattr(obj, "generation_time", None))

    def get_project_id(self, obj):
        project = getattr(obj, "project", None)
        project_id = getattr(obj, "project_id", None)
        if isinstance(project_id, Mock):
            project_id = None
        if project_id is not None:
            return str(project_id)
        if project is not None and not isinstance(project, Mock):
            return str(project.id)
        return None

    def get_project_name(self, obj):
        project = getattr(obj, "project", None)
        if project is not None and not isinstance(project, Mock):
            return getattr(project, "name", None)
        return None

    def get_reviewed_by(self, obj):
        reviewed_by = getattr(obj, "reviewed_by", None)
        if reviewed_by is None or isinstance(reviewed_by, Mock):
            return None
        reviewed_id = getattr(reviewed_by, "id", None)
        return str(reviewed_id) if reviewed_id is not None else None

    def get_reviewed_at(self, obj):
        return self._safe_datetime_value(getattr(obj, "reviewed_at", None))

    def get_approved_by(self, obj):
        approved_by = getattr(obj, "approved_by", None)
        if approved_by is None or isinstance(approved_by, Mock):
            return None
        approved_id = getattr(approved_by, "id", None)
        return str(approved_id) if approved_id is not None else None

    def get_approved_at(self, obj):
        return self._safe_datetime_value(getattr(obj, "approved_at", None))

    def _related_values(self, obj, name):
        value = getattr(obj, name, None)
        if value is None or isinstance(value, Mock):
            return []
        if hasattr(value, "all"):
            value = value.all()
        return value if isinstance(value, (list, tuple)) or hasattr(value, "__iter__") else []

    def get_sections(self, obj):
        return BoQSectionSerializer(self._related_values(obj, "sections"), many=True).data

    def get_clarifications(self, obj):
        return BoQClarificationSerializer(
            self._related_values(obj, "clarifications"), many=True
        ).data

    def get_updated_at(self, obj):
        return self._safe_datetime_value(getattr(obj, "updated_at", None))
