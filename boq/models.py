import uuid
import os
from decimal import Decimal
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone
from django.core.files.storage import default_storage
from core.models import BaseTenantModel
from projects.models import Project
from django.conf import settings

class BoQStatus(models.TextChoices):

    DRAFT = (
        "draft",
        "Draft"
    )

    VALIDATING = (
        "validating",
        "Validating"
    )

    REVIEW_PENDING = (
        "review_pending",
        "Review Pending"
    )

    APPROVED = (
        "approved",
        "Approved"
    )

    REJECTED = (
        "rejected",
        "Rejected"
    )

    PRICED = (
        "priced",
        "Priced"
    )

    SEALED = (
        "sealed",
        "Sealed"
    )


class BoQItemReviewStatus(models.TextChoices):
    DRAFT = ("draft", "Draft")
    PENDING_REVIEW = ("pending_review", "Pending review")
    APPROVED = ("approved", "Approved")
    REJECTED = ("rejected", "Rejected")
    NEEDS_REVISION = ("needs_revision", "Needs revision")


class BoQ(BaseTenantModel):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="boqs"
    )

    name = models.CharField(
        max_length=255
    )

    status = models.CharField(
        max_length=30,
        choices=BoQStatus.choices,
        default=BoQStatus.DRAFT,
    )

    total_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0
    )

    # AI metadata

    ai_confidence_score = models.FloatField(
        default=0.0
    )

    ai_model = models.CharField(
        max_length=100,
        null=True,
        blank=True
    )

    generation_time = models.FloatField(
        null=True,
        blank=True
    )

    validation_summary = models.JSONField(
        default=dict,
        blank=True
    )

    # QS review workflow

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_boqs",
    )

    reviewed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    # Approval workflow

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_boqs",
    )

    approved_at = models.DateTimeField(
        null=True,
        blank=True,
    )


    rejection_reason = models.TextField(
        null=True,
        blank=True
    )


    is_frozen = models.BooleanField(
        default=False
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )


    class Meta:
        indexes = [
            models.Index(
                fields=["status"]
            ),
        ]


    def __str__(self):
        return self.name

    def recalculate_total(self):
        """
        Recompute ``total_amount`` from the persisted line-item amounts.

        BoQ item amounts change through several paths (AI generation, pricing,
        manual edits, deletions), so the denormalised total must be refreshed
        whenever items change — otherwise the pricing-review screen shows a
        stale figure. Uses ``_base_manager`` so it works regardless of the
        ambient tenant context, and only writes when the value actually moves.
        """
        from django.db.models import Sum

        total = (
            BoQItem._base_manager.filter(
                section__boq=self,
                deleted_at__isnull=True,
            )
            .aggregate(total=Sum("amount"))
            .get("total")
        ) or Decimal("0")

        if self.total_amount != total:
            self.total_amount = total
            self.save(update_fields=["total_amount", "updated_at"])
        return total


class BoQItem(BaseTenantModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    section = models.ForeignKey("BoQSection", on_delete=models.CASCADE, related_name="items")

    item_no = models.CharField(max_length=50)

    description = models.TextField()

    unit = models.CharField(max_length=50)

    quantity = models.DecimalField(max_digits=12, decimal_places=3)

    # Human-readable arithmetic used for the measured quantity, e.g.
    # ``(2 * 5.4 * 3.0) - (2 * 0.9 * 2.1)``.
    quantity_calculation = models.TextField(blank=True, default="")

    rate = models.DecimalField(max_digits=12, decimal_places=2)

    amount = models.DecimalField(max_digits=15, decimal_places=2)

    confidence_score = models.FloatField(default=0.0)

    source_reference = models.TextField(null=True, blank=True)  # PDF trace

    # References to retained AI-readable drawing crops supporting this item.
    source_evidence_ids = models.JSONField(default=list, blank=True)

    # AI market-rate build-up, assumptions, confidence, and sourcing note.
    rate_explanation = models.JSONField(default=dict, blank=True)

    review_status = models.CharField(
        max_length=30,
        choices=BoQItemReviewStatus.choices,
        default=BoQItemReviewStatus.DRAFT,
    )

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_boq_items",
    )

    reviewed_at = models.DateTimeField(null=True, blank=True)

    rejection_reason = models.TextField(null=True, blank=True)

    audit_trail = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    is_ai_generated = models.BooleanField(default=True)

    # Legacy marker retained for records created by the previous fallback flow.
    is_fallback = models.BooleanField(default=False)

    # Records the origin of a generated or repriced rate.
    rate_source = models.CharField(
        max_length=30,
        null=True,
        blank=True,
    )

    last_edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="edited_boq_items"
    )

    last_edited_at = models.DateTimeField(null=True, blank=True)

    def record_audit_event(self, action, actor=None, **payload):
        event = {
            "action": action,
            "actor_id": str(actor.id) if actor is not None and hasattr(actor, "id") else None,
            "timestamp": timezone.now().isoformat(),
        }
        event.update(payload)
        trail = list(self.audit_trail or [])
        trail.append(event)
        self.audit_trail = trail
        return self

    def save(self, *args, **kwargs):
        if self.section.boq.is_frozen:
            raise ValueError("Cannot edit frozen BoQ")

        self.amount = self.quantity * self.rate
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.item_no} - {self.description[:50]}"

class BoQSection(BaseTenantModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    boq = models.ForeignKey("BoQ", on_delete=models.CASCADE, related_name="sections")

    name = models.CharField(max_length=255)  # e.g. "Substructure"

    order = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order"]

    def __str__(self):
        return self.name


class BoQClarification(BaseTenantModel):
    class Status(models.TextChoices):
        PENDING = ("pending", "Pending")
        PROCESSING = ("processing", "Processing")
        FAILED = ("failed", "Failed")
        RESOLVED = ("resolved", "Resolved")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    boq = models.ForeignKey(
        BoQ,
        on_delete=models.CASCADE,
        related_name="clarifications",
    )
    question = models.TextField()
    work_scope = models.TextField(blank=True)
    source_reference = models.TextField(blank=True)
    source_evidence = models.TextField(blank=True)
    source_evidence_ids = models.JSONField(default=list, blank=True)
    response = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    response_history = models.JSONField(default=list, blank=True)
    resolution_item_ids = models.JSONField(default=list, blank=True)
    processing_error = models.TextField(blank=True)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="answered_boq_clarifications",
    )
    answered_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Clarification for {self.boq_id}: {self.question[:60]}"


def drawing_evidence_upload_path(instance, filename):
    safe_filename = os.path.basename(filename)
    return (
        f"boq/drawing-evidence/{instance.organization_id}/"
        f"{instance.document_id}/{safe_filename}"
    )


class DrawingEvidence(BaseTenantModel):
    document = models.ForeignKey(
        "documents.UploadedDocument",
        on_delete=models.CASCADE,
        related_name="drawing_evidence",
    )
    page_number = models.PositiveIntegerField()
    region = models.CharField(max_length=30)
    # Tenant and document UUIDs make the full stored path longer than the
    # FileField default of 100 characters, especially with storage suffixes.
    image = models.ImageField(upload_to=drawing_evidence_upload_path, max_length=512)
    extracted_data = models.JSONField(default=dict, blank=True)
    ai_model = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["document_id", "page_number", "region"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "page_number", "region"],
                name="boq_unique_drawing_evidence_region",
            )
        ]

    def __str__(self):
        return f"{self.document_id} page {self.page_number} {self.region}"


@receiver(post_delete, sender=DrawingEvidence)
def delete_drawing_evidence_image(sender, instance, **kwargs):
    """Remove retained crop images when evidence rows or source documents go."""
    if instance.image and default_storage.exists(instance.image.name):
        default_storage.delete(instance.image.name)


class BoQEvaluationRun(BaseTenantModel):
    candidate_boq = models.ForeignKey(
        BoQ,
        on_delete=models.CASCADE,
        related_name="candidate_evaluations",
    )
    reference_boq = models.ForeignKey(
        BoQ,
        on_delete=models.CASCADE,
        related_name="reference_evaluations",
    )
    metrics = models.JSONField(default=dict)
    match_details = models.JSONField(default=dict)
    match_threshold = models.FloatField(default=0.72)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="boq_evaluation_runs",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"BoQ evaluation {self.candidate_boq_id} vs {self.reference_boq_id}"
