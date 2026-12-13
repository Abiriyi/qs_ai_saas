# documents/models.py

import os
import uuid
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.core.files.storage import default_storage

from core.models import BaseTenantModel
from documents.enums import DocumentStatus
from projects.models import Project


def delete_project_uploads(project_id):
    """Delete every stored file under a project's upload directory.

    Deleting document records removes files referenced by their FileFields,
    but older uploads may have been left without a database record. Sweep the
    project directory as well so those files are removed with the project.
    """
    directory = f"uploads/projects/{project_id}"
    _delete_upload_directory(directory)


def _delete_upload_directory(directory):
    try:
        subdirs, files = default_storage.listdir(directory)
    except (FileNotFoundError, NotADirectoryError):
        return
    for filename in files:
        default_storage.delete(f"{directory}/{filename}")
    for subdir in subdirs:
        _delete_upload_directory(f"{directory}/{subdir}")
    try:
        path = default_storage.path(directory)
        if os.path.isdir(path) and not os.listdir(path):
            os.rmdir(path)
    except (NotImplementedError, OSError):
        pass


def project_upload_path(instance, filename):
    """Store each project's drawings in a dedicated folder.

    Files are placed under ``media/uploads/projects/<project_id>/<filename>``
    so every project has its own isolated directory.
    """
    project_id = instance.project_id if instance.project_id else "unassigned"
    return f"uploads/projects/{project_id}/{filename}"


class UploadedDocument(BaseTenantModel):

    DOCUMENT_TYPE_CHOICES = [
        ("drawing", "Drawing"),
        ("specification", "Specification"),
        ("other", "Other"),
    ]

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    file = models.FileField(
        upload_to=project_upload_path
    )

    document_type = models.CharField(
        max_length=50,
        choices=DOCUMENT_TYPE_CHOICES,
        default="drawing",
    )

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="documents",
        null=True,
        blank=True,
    )

    original_filename = models.CharField(
        max_length=255
    )

    extracted_text = models.TextField(
        blank=True,
        null=True,
    )

    status = models.CharField(
        max_length=50,
        choices=DocumentStatus.choices,
        default=DocumentStatus.PENDING,
    )

    processing_error = models.TextField(
        blank=True,
        null=True,
    )

    uploaded_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    @property
    def badge_class(self):
        """Return the CSS badge class for the document's status."""
        return {
            "processed": "success",
            "review_pending": "success",
            "pending": "warning",
            "processing": "info",
            "structuring": "info",
            "pricing": "info",
            "failed": "danger",
        }.get(self.status, "info")

    @property
    def can_retry(self):
        """Whether the document can be re-queued for processing.

        Retryable states: terminal failures (``failed``), any mid-pipeline
        state that may have been abandoned by a worker
        (``processing`` / ``structuring`` / ``pricing``), and processed
        documents with an earlier processing error. ``pending`` documents are
        already queued, and ``review_pending`` documents processed successfully.
        """
        if self.status in {
            DocumentStatus.FAILED,
            DocumentStatus.PROCESSING,
            DocumentStatus.STRUCTURING,
            DocumentStatus.PRICING,
        }:
            return True
        if self.status == DocumentStatus.PROCESSED and self.processing_error:
            return True
        return False

    class Meta:

        ordering = ["-uploaded_at"]


@receiver(post_delete, sender=UploadedDocument)
def delete_document_file_on_delete(sender, instance, **kwargs):
    """
    Delete the actual PDF file from storage when an UploadedDocument record
    is deleted. This prevents orphaned files from accumulating in the media
    directory when documents or projects are removed.
    """
    if instance.file and default_storage.exists(instance.file.name):
        default_storage.delete(instance.file.name)
