from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import connections
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from boq.models import BoQ, BoQClarification, BoQItem, BoQItemReviewStatus, BoQStatus, DrawingEvidence
from boq.services.workflow import BoQWorkflowError, BoQWorkflowService
from boq.tasks import finish_ai_boq_task, resolve_boq_clarification_task
from core.forms import OrganizationSignupForm, ProjectIntakeForm, UserLoginForm
from core.ratelimit import (
    LOGIN_PER_EMAIL_LIMIT,
    LOGIN_PER_EMAIL_WINDOW,
    LOGIN_PER_IP_LIMIT,
    LOGIN_PER_IP_WINDOW,
    SIGNUP_PER_IP_LIMIT,
    SIGNUP_PER_IP_WINDOW,
    check_rate_limit,
    get_client_ip,
)
from documents.enums import DocumentStatus
from documents.models import UploadedDocument, delete_project_uploads
from documents.tasks import process_document_task
from projects.models import Project


def healthz(request):
    """
    Dependency-free liveness probe for the load balancer / Fly.io.

    Kept intentionally dependency-free: it never touches the database, cache,
    or object storage, so it reflects whether the web process is serving
    requests. ``readyz`` reports database and cache availability separately.
    """
    return JsonResponse({"status": "ok"})


def readyz(request):
    """Report whether critical web dependencies can accept application work."""
    checks = {"database": False, "cache": False}

    try:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT 1")
            checks["database"] = cursor.fetchone()[0] == 1
    except Exception:
        pass

    try:
        cache_key = f"readiness-probe:{uuid4().hex}"
        cache.set(cache_key, "ok", timeout=5)
        checks["cache"] = cache.get(cache_key) == "ok"
    except Exception:
        pass

    ready = all(checks.values())
    return JsonResponse(
        {"status": "ok" if ready else "unavailable", "checks": checks},
        status=200 if ready else 503,
    )


@login_required(login_url="login")
def drawing_evidence_image(request, evidence_id):
    evidence = get_object_or_404(
        DrawingEvidence.objects.filter(organization=request.user.organization),
        pk=evidence_id,
    )
    return FileResponse(evidence.image.open("rb"), content_type="image/png")


def home(request):
    features = [
        {
            "title": "Instant BoQ generation",
            "description": "Turn uploaded documents into structured Bill of Quantities in minutes.",
        },
        {
            "title": "AI pricing engine",
            "description": "Use rate libraries and confidence scoring to drive faster, auditable estimates.",
        },
        {
            "title": "Multi-tenant control",
            "description": "Manage organizations, users, and project boundaries with secure tenancy isolation.",
        },
    ]

    stats = [
        {"label": "Projects", "value": "1.2K+"},
        {"label": "Audit coverage", "value": "99.8%"},
        {"label": "Avg. turnaround", "value": "3.4x"},
    ]

    return render(
        request,
        "home.html",
        {
            "page_title": "QS AI SaaS",
            "features": features,
            "stats": stats,
        },
    )


def auth_page(request):
    mode = request.GET.get("mode", "login")
    if mode not in {"login", "signup"}:
        mode = "login"

    login_form = UserLoginForm(request, data=request.POST or None, prefix="login")
    signup_form = OrganizationSignupForm(request.POST or None, prefix="signup")

    client_ip = get_client_ip(request)

    if request.method == "POST" and "login_submit" in request.POST:
        # Throttle sign-in attempts by source IP and by the submitted email so
        # a single attacker IP (or a targeted account) can't brute-force a
        # password. Both counters are incremented on every attempt.
        email = (request.POST.get("login-username") or "").strip().lower()

        ip_ok, ip_retry = check_rate_limit(
            f"login-ip:{client_ip}",
            LOGIN_PER_IP_LIMIT,
            LOGIN_PER_IP_WINDOW,
        )
        email_ok, email_retry = (True, 0)
        if email:
            email_ok, email_retry = check_rate_limit(
                f"login-email:{email}",
                LOGIN_PER_EMAIL_LIMIT,
                LOGIN_PER_EMAIL_WINDOW,
            )

        if not (ip_ok and email_ok):
            retry = max(ip_retry, email_retry)
            messages.error(
                request,
                f"Too many sign-in attempts. Please wait {retry // 60 or 1} "
                f"minute(s) and try again.",
            )
            return render(
                request,
                "auth.html",
                {
                    "page_title": "Sign in | QS AI",
                    "mode": mode,
                    "login_form": login_form,
                    "signup_form": signup_form,
                    "throttled": True,
                },
                status=429,
            )

        if login_form.is_valid():
            user = login_form.get_user()
            login(request, user)
            messages.success(request, "Welcome back to QS AI.")
            return redirect("dashboard")

    if request.method == "POST" and "signup_submit" in request.POST:
        # Throttle workspace creation by IP to discourage mass signups.
        signup_ok, signup_retry = check_rate_limit(
            f"signup-ip:{client_ip}",
            SIGNUP_PER_IP_LIMIT,
            SIGNUP_PER_IP_WINDOW,
        )
        if not signup_ok:
            messages.error(
                request,
                "Too many accounts created from this address. "
                "Please try again later.",
            )
            return render(
                request,
                "auth.html",
                {
                    "page_title": "Sign in | QS AI",
                    "mode": mode,
                    "login_form": login_form,
                    "signup_form": signup_form,
                    "throttled": True,
                },
                status=429,
            )

        if signup_form.is_valid():
            user = signup_form.save()
            login(request, user)
            messages.success(request, "Your workspace is ready.")
            return redirect("dashboard")

    return render(
        request,
        "auth.html",
        {
            "page_title": "Sign in | QS AI",
            "mode": mode,
            "login_form": login_form,
            "signup_form": signup_form,
        },
    )


@login_required(login_url="login")
def dashboard(request):
    projects = (
        Project.objects.filter(organization=request.user.organization)
        .order_by("-updated_at")
        .only("id", "name", "status", "updated_at", "created_at")
    )

    status_map = {
        "draft": ("Draft", "warning"),
        "processing": ("Processing", "info"),
        "completed": ("Completed", "success"),
        "archived": ("Archived", "info"),
    }
    project_rows = []
    for project in projects:
        label, css_class = status_map.get(project.status, ("Draft", "warning"))
        project_rows.append(
            {
                "id": project.id,
                "name": project.name,
                "status": label,
                "status_class": css_class,
                "last_update": project.updated_at.strftime("%d %b %Y"),
                "value": "₦0",
            }
        )

    open_projects = projects.filter(status__in=["draft", "processing"]).count()
    completed_projects = projects.filter(status="completed").count()
    summary_cards = [
        {"label": "Open projects", "value": str(open_projects), "delta": f"{completed_projects} completed"},
        {"label": "Workspace", "value": request.user.organization.name[:18], "delta": request.user.organization.subscription_plan.title()},
        {"label": "Recent reviews", "value": str(min(4, len(project_rows))), "delta": "Ready for signoff"},
        {"label": "Projects", "value": str(projects.count()), "delta": "Across this tenant"},
    ]

    return render(
        request,
        "dashboard.html",
        {
            "page_title": "Dashboard | QS AI",
            "summary_cards": summary_cards,
            "projects": project_rows,
            "workspace_name": request.user.organization.name,
        },
    )


def project_workflow(request):
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"

    if not request.user.is_authenticated:
        if is_ajax:
            return JsonResponse(
                {"error": "You must be signed in to create a project."},
                status=401,
            )
        return redirect("login")

    form = ProjectIntakeForm(request.POST or None, request.FILES or None)

    if request.method == "POST":
        if form.is_valid():
            project = form.save(request.user)

            if is_ajax:
                return JsonResponse(
                    {
                        "success": True,
                        "project_id": str(project.id),
                        "project_name": project.name,
                    }
                )
            messages.success(request, f"Project '{project.name}' created.")
            return redirect("dashboard")

        if is_ajax:
            errors = {}
            for field, messages_list in form.errors.items():
                errors[field] = messages_list
            return JsonResponse(
                {"error": "Please correct the errors below.", "errors": errors},
                status=400,
            )

    return render(
        request,
        "project_workflow.html",
        {
            "page_title": "Project intake | QS AI",
            "form": form,
        },
    )


@login_required(login_url="login")
def project_detail(request, pk):
    project = get_object_or_404(
        Project.objects.filter(organization=request.user.organization),
        pk=pk,
    )

    # Handle additional drawing uploads from the project detail page.
    if request.method == "POST" and request.FILES.getlist("file"):
        uploaded_files = request.FILES.getlist("file")
        max_upload_size = getattr(
            settings,
            "DOCUMENT_MAX_UPLOAD_SIZE",
            100 * 1024 * 1024,
        )
        created = []
        for uploaded_file in uploaded_files:
            if uploaded_file.size > max_upload_size:
                messages.error(
                    request,
                    f"File '{uploaded_file.name}' exceeds the maximum allowed size.",
                )
                continue
            if Path(uploaded_file.name).suffix.lower() != ".pdf":
                messages.error(
                    request,
                    f"Only PDF files are allowed ({uploaded_file.name}).",
                )
                continue
            document = UploadedDocument.objects.create(
                organization=request.user.organization,
                project=project,
                file=uploaded_file,
                original_filename=uploaded_file.name,
                status=DocumentStatus.PENDING,
            )
            process_document_task.delay(
                str(document.id), org_id=str(document.organization_id)
            )
            created.append(document.original_filename)
        if created:
            messages.success(
                request,
                f"Uploaded {len(created)} file(s): {', '.join(created)}.",
            )
        return redirect("project_detail", pk=project.pk)

    status_map = {
        "draft": ("Draft", "warning"),
        "processing": ("Processing", "info"),
        "completed": ("Completed", "success"),
        "archived": ("Archived", "info"),
    }
    status_label, status_class = status_map.get(project.status, ("Draft", "warning"))

    documents = project.documents.select_related("project").order_by("-uploaded_at")
    boq_summary = project.boqs.order_by("-updated_at").first()
    has_extracted_documents = project.documents.exclude(
        extracted_text__isnull=True
    ).exclude(extracted_text="").exists()

    return render(
        request,
        "project_detail.html",
        {
            "page_title": f"{project.name} | QS AI",
            "project": project,
            "status_label": status_label,
            "status_class": status_class,
            "documents": documents,
            "boq_summary": boq_summary,
            "has_extracted_documents": has_extracted_documents,
        },
    )


@login_required(login_url="login")
def generate_boq(request, pk):
    """Generate a BoQ from the project's processed uploaded documents."""
    project = get_object_or_404(
        Project.objects.filter(organization=request.user.organization),
        pk=pk,
    )

    if request.method != "POST":
        return redirect("project_detail", pk=project.pk)

    documents = project.documents.exclude(
        extracted_text__isnull=True
    ).exclude(extracted_text="")
    if not documents.exists():
        messages.error(
            request,
            "No extracted text found for this project. Upload documents and wait for processing to complete before generating a BoQ.",
        )
        return redirect("project_detail", pk=project.pk)

    text_parts = []
    for doc in documents:
        if doc.extracted_text:
            text_parts.append(
                f"--- Document: {doc.original_filename} ---\n{doc.extracted_text}"
            )

    if not text_parts:
        messages.error(
            request,
            "No extracted text available from the uploaded documents. Please try again after processing completes.",
        )
        return redirect("project_detail", pk=project.pk)

    text = "\n\n".join(text_parts)

    try:
        task = finish_ai_boq_task.delay(
            text=text,
            project_id=str(project.id),
            user_id=str(request.user.id),
            org_id=str(request.user.organization_id),
        )
        messages.success(
            request,
            f"BoQ generation has been queued (task {task.id}). "
            "Refresh this page shortly — the BoQ will appear in the BoQ status section once complete.",
        )
    except Exception as exc:
        messages.error(request, f"BoQ generation could not be queued: {exc}")

    return redirect("project_detail", pk=project.pk)


@login_required(login_url="login")
def retry_document(request, pk, document_id):
    """Re-queue a failed, stuck, or errored document for processing."""
    project = get_object_or_404(
        Project.objects.filter(organization=request.user.organization),
        pk=pk,
    )
    document = get_object_or_404(
        UploadedDocument.objects.filter(
            organization=request.user.organization, project=project
        ),
        pk=document_id,
    )

    if request.method != "POST":
        return redirect("project_detail", pk=project.pk)

    if not document.can_retry:
        messages.error(
            request,
            f"'{document.original_filename}' is already {document.status|title}. "
            f"No action needed.",
        )
        return redirect("project_detail", pk=project.pk)

    document.status = DocumentStatus.PENDING
    document.processing_error = ""
    document.save(
        update_fields=["status", "processing_error", "updated_at"]
    )
    process_document_task.delay(
        str(document.id), org_id=str(document.organization_id)
    )
    messages.success(
        request,
        f"Re-queued '{document.original_filename}' for processing.",
    )
    return redirect("project_detail", pk=project.pk)


@login_required(login_url="login")
def delete_project(request, pk):
    """Delete a project and all its related documents and BoQs.

    Deletes the actual PDF files from storage for every associated document
    before cascading the database delete, so no orphaned files are left behind
    in the media directory.
    """
    project = get_object_or_404(
        Project.objects.filter(organization=request.user.organization),
        pk=pk,
    )

    if request.method != "POST":
        return redirect("project_detail", pk=project.pk)

    project_name = project.name

    # Remove all project files, including leftovers without a document row.
    delete_project_uploads(project.pk)

    project.delete()  # CASCADE deletes related documents and BoQs
    messages.success(request, f"Project '{project_name}' has been deleted.")
    return redirect("dashboard")


@login_required(login_url="login")
def project_pricing_review(request, pk):
    project = get_object_or_404(
        Project.objects.filter(organization=request.user.organization),
        pk=pk,
    )

    boq = (
        project.boqs.select_related("project")
        .prefetch_related("sections__items", "clarifications")
        .order_by("-updated_at")
        .first()
    )

    if request.method == "POST" and boq:
        clarification_id = request.POST.get("clarification_id")
        clarification_response = (
            request.POST.get("clarification_response") or ""
        ).strip()
        if clarification_id:
            clarification = BoQClarification.objects.filter(
                organization=request.user.organization,
                boq=boq,
                pk=clarification_id,
            ).first()
            if clarification is None:
                messages.error(request, "Clarification not found.")
            elif not clarification_response:
                messages.error(request, "Enter the missing dimension or specification before submitting.")
            elif boq.is_frozen or boq.status not in {BoQStatus.DRAFT, BoQStatus.REVIEW_PENDING}:
                messages.error(request, "This BoQ is locked. Create a new BoQ revision before resolving clarifications.")
            elif clarification.status in {
                BoQClarification.Status.PROCESSING,
                BoQClarification.Status.RESOLVED,
            }:
                messages.info(request, "This clarification is already processing or resolved.")
            else:
                history = list(clarification.response_history or [])
                history.append(
                    {
                        "question": clarification.question,
                        "response": clarification_response,
                        "answered_by": str(request.user.id),
                        "submitted_at": timezone.now().isoformat(),
                    }
                )
                clarification.response = clarification_response
                clarification.response_history = history
                clarification.status = BoQClarification.Status.PROCESSING
                clarification.processing_error = ""
                clarification.answered_by = request.user
                clarification.answered_at = timezone.now()
                clarification.save(
                    update_fields=[
                        "response",
                        "response_history",
                        "status",
                        "processing_error",
                        "answered_by",
                        "answered_at",
                        "updated_at",
                    ]
                )
                try:
                    resolve_boq_clarification_task.delay(
                        clarification_id=str(clarification.id),
                        org_id=str(request.user.organization_id),
                    )
                    messages.success(
                        request,
                        "Answer submitted. AI is measuring and pricing only the affected work for QS review.",
                    )
                except Exception as exc:
                    clarification.status = BoQClarification.Status.FAILED
                    clarification.processing_error = f"Could not queue AI resolution: {exc}"
                    clarification.save(
                        update_fields=["status", "processing_error", "updated_at"]
                    )
                    messages.error(
                        request,
                        "The answer was saved, but AI resolution could not be queued. You can retry it.",
                    )
            return redirect("project_pricing_review", pk=project.pk)

        item_id = request.POST.get("item_id")
        item_action = request.POST.get("item_action")
        item_reason = (request.POST.get("item_reason") or "").strip()

        if item_id and item_action:
            item = (
                BoQItem.objects.filter(
                    organization=request.user.organization,
                    section__boq=boq,
                    pk=item_id,
                )
                .select_related("section")
                .first()
            )
            if item is None:
                messages.error(request, "Item not found.")
            else:
                try:
                    if item_action == "approve":
                        BoQWorkflowService.approve_item(item, request.user)
                        messages.success(request, f"Item {item.item_no} approved.")
                    elif item_action == "reject":
                        reason = item_reason or "Rejected during item review."
                        BoQWorkflowService.reject_item(item, request.user, reason)
                        messages.warning(request, f"Item {item.item_no} rejected.")
                    elif item_action == "needs_revision":
                        reason = item_reason or "Item requires revision."
                        BoQWorkflowService.request_item_revision(item, request.user, reason)
                        messages.info(request, f"Item {item.item_no} sent back for revision.")
                    else:
                        messages.error(request, "Invalid item action.")
                except BoQWorkflowError as exc:
                    messages.error(request, str(exc))
            return redirect("project_pricing_review", pk=project.pk)

        action = request.POST.get("decision_action")
        reason = (request.POST.get("decision_reason") or "").strip()

        if action in {"approve", "reject"}:
            try:
                if boq.status == "draft":
                    BoQWorkflowService.submit_for_review(boq)

                if action == "approve":
                    BoQWorkflowService.approve(boq, request.user)
                    messages.success(request, "Estimate approved and ready for pricing.")
                else:
                    BoQWorkflowService.reject(
                        boq,
                        request.user,
                        reason or "Changes requested by reviewer.",
                    )
                    messages.warning(request, "Estimate returned for changes.")
            except BoQWorkflowError as exc:
                messages.error(request, str(exc))

            return redirect("project_pricing_review", pk=project.pk)

    sections = []
    review_summary = {
        "draft": 0,
        "pending_review": 0,
        "approved": 0,
        "rejected": 0,
        "needs_revision": 0,
    }

    if boq:
        sections = list(boq.sections.all().prefetch_related("items").order_by("order"))
        for section in sections:
            for item in section.items.all():
                review_summary[item.review_status] = review_summary.get(item.review_status, 0) + 1

    clarification_records = list(boq.clarifications.all()) if boq else []
    legacy_clarifications = []
    if boq and not clarification_records:
        legacy_clarifications = (boq.validation_summary or {}).get("clarifications", [])

    summary_total = boq.total_amount if boq else 0
    summary_total_display = f"₦{summary_total:,.2f}" if summary_total else "₦0.00"
    status_text = boq.status.replace("_", " ").title() if boq else "Pending"
    validation_summary = getattr(boq, "validation_summary", {}) if boq else {}

    return render(
        request,
        "project_pricing_review.html",
        {
            "page_title": f"Pricing review | {project.name}",
            "project": project,
            "boq": boq,
            "sections": sections,
            "summary_total": summary_total,
            "summary_total_display": summary_total_display,
            "status_text": status_text,
            "review_summary": review_summary,
            "boq_clarifications": clarification_records,
            "legacy_clarifications": legacy_clarifications,
            "boq_warnings": validation_summary.get("warnings", []),
            "review_status_choices": BoQItemReviewStatus,
        },
    )
