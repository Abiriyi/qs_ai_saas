import logging

from celery import shared_task

from boq.services.generation_service import BoQGenerationService
from boq.services.drawing_vision_extractor import DrawingVisionResponseError
from boq.models import BoQClarification
from boq.services.clarification_service import BoQClarificationService
from core.tasks import TenantAwareTask
from projects.models import Project
from users.models import User

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    base=TenantAwareTask,
    autoretry_for=(Exception,),
    dont_autoretry_for=(DrawingVisionResponseError,),
    retry_backoff=60,
    max_retries=5,
)
def finish_ai_boq_task(
    self,
    *,
    text,
    project_id,
    user_id=None,
    org_id=None,
):
    """
    Generate a BoQ and route it to review without allowing unsafe auto-approval.
    """
    project = Project.objects.select_related("created_by", "organization").get(id=project_id)

    if user_id:
        user = User.objects.get(id=user_id)
    else:
        user = project.created_by

    result = BoQGenerationService.finish_safely(
        text=text,
        project=project,
        user=user,
        drawing_documents=project.documents.filter(
            document_type="drawing"
        ).order_by("uploaded_at"),
    )

    logger.info(
        "Finish-safe BoQ task completed for project %s: %s",
        project_id,
        result,
    )

    return result


@shared_task(
    bind=True,
    base=TenantAwareTask,
    autoretry_for=(Exception,),
    retry_backoff=60,
    max_retries=5,
)
def resolve_boq_clarification_task(self, *, clarification_id, org_id=None):
    clarification = BoQClarification.objects.select_related("boq", "answered_by").get(
        id=clarification_id
    )
    if clarification.status == BoQClarification.Status.RESOLVED:
        return {"status": clarification.status, "items": clarification.resolution_item_ids}

    clarification.status = BoQClarification.Status.PROCESSING
    clarification.processing_error = ""
    clarification.save(update_fields=["status", "processing_error", "updated_at"])
    try:
        result = BoQClarificationService.resolve(clarification_id)
    except Exception as exc:
        clarification.status = BoQClarification.Status.FAILED
        clarification.processing_error = str(exc)
        clarification.save(update_fields=["status", "processing_error", "updated_at"])
        logger.exception("BoQ clarification resolution failed: %s", clarification_id)
        raise

    logger.info(
        "BoQ clarification %s resolved with result %s",
        clarification_id,
        result,
    )
    return result
