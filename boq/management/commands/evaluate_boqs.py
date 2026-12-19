import json

from django.core.management.base import BaseCommand, CommandError

from boq.models import BoQ, BoQEvaluationRun
from boq.services.evaluation import evaluate_boq_pair
from core.tenant import reset_current_org, set_current_org


class Command(BaseCommand):
    help = "Compare an AI-generated BoQ against a QS-prepared reference BoQ and save the metrics."

    def add_arguments(self, parser):
        parser.add_argument("--candidate", required=True, help="AI-generated BoQ UUID")
        parser.add_argument("--reference", required=True, help="QS-prepared reference BoQ UUID")
        parser.add_argument("--threshold", type=float, default=0.72)

    def handle(self, *args, **options):
        threshold = options["threshold"]
        if not 0 <= threshold <= 1:
            raise CommandError("--threshold must be between 0 and 1")
        try:
            candidate = BoQ._base_manager.select_related("organization", "project").get(
                pk=options["candidate"]
            )
            reference = BoQ._base_manager.select_related("organization", "project").get(
                pk=options["reference"]
            )
        except BoQ.DoesNotExist as exc:
            raise CommandError("Candidate or reference BoQ was not found.") from exc

        if candidate.organization_id != reference.organization_id:
            raise CommandError("The candidate and reference BoQs must belong to the same organization.")
        if candidate.project_id != reference.project_id:
            raise CommandError("The candidate and reference BoQs must belong to the same project.")

        token = set_current_org(candidate.organization)
        try:
            metrics, details = evaluate_boq_pair(
                candidate,
                reference,
                threshold=threshold,
            )
            run = BoQEvaluationRun.objects.create(
                organization=candidate.organization,
                candidate_boq=candidate,
                reference_boq=reference,
                metrics=metrics,
                match_details=details,
                match_threshold=threshold,
            )
        finally:
            reset_current_org(token)

        self.stdout.write(
            json.dumps(
                {"evaluation_run_id": str(run.id), **metrics},
                ensure_ascii=False,
                indent=2,
            )
        )
