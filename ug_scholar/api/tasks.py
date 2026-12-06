import logging

from celery import shared_task
from django.conf import settings
from django.db import close_old_connections
from django.db.models import Q
from django.utils import timezone

from api.models import SyncRun
from api.providers.base import ProviderRateLimitError
from api.services.sync import process_sync_run
from api.services.scheduling import queue_due_sync


logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=5,
)
def process_sync_run_task(self, run_id):
    """Process one durable sync run and resume safely after worker failure."""

    close_old_connections()
    try:
        run = SyncRun.objects.get(pk=run_id)
        completed = process_sync_run(run)
        return {
            "run_id": completed.pk,
            "status": completed.status,
            "processed_profiles": completed.processed_profiles,
            "updated_publications": completed.updated_publications,
            "failed_profiles": completed.failed_profiles,
        }
    except SyncRun.DoesNotExist:
        logger.warning("Discarding task for deleted sync run #%s", run_id)
        return {"run_id": run_id, "status": "deleted"}
    except Exception as exc:
        # The service checkpoints PENDING while it still holds the execution
        # lock. Only publish a retry here; never overwrite a new worker's state.
        if isinstance(exc, ProviderRateLimitError):
            countdown = settings.SERPAPI_RATE_LIMIT_RETRY_SECONDS
        else:
            countdown = settings.SCHOLAR_TRANSIENT_RETRY_SECONDS
        raise self.retry(exc=exc, countdown=countdown)
    finally:
        close_old_connections()


@shared_task(ignore_result=True)
def dispatch_pending_sync_runs(limit=100):
    """Re-enqueue pending work missed during a broker or worker outage."""

    run_ids = list(
        SyncRun.objects.filter(
            status__in=[SyncRun.Status.PENDING, SyncRun.Status.RUNNING]
        )
        .filter(
            Q(next_attempt_at__isnull=True)
            | Q(next_attempt_at__lte=timezone.now())
        )
        .order_by("created_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    for run_id in run_ids:
        process_sync_run_task.delay(run_id)
    return len(run_ids)


@shared_task(ignore_result=True)
def schedule_automatic_sync():
    """Check the durable two-day deadline, including missed runs after downtime."""

    run, created = queue_due_sync()
    return {"run_id": run.pk if run else None, "created": created}


def enqueue_sync_run(run_id):
    """Publish a task without turning a temporary Redis outage into a 500."""

    try:
        process_sync_run_task.delay(run_id)
    except Exception:
        logger.exception(
            "Could not publish sync run #%s; Celery beat will retry it.",
            run_id,
        )
        SyncRun.objects.filter(
            pk=run_id,
            status=SyncRun.Status.PENDING,
        ).update(error="Waiting for the background task service.")
