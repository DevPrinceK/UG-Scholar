from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from api.models import Profile, SyncRun, SyncSchedule
from api.providers import ProviderError, get_provider
from api.providers.base import safe_provider_error
from api.services.sync import queue_sync


def queue_due_sync(now=None):
    """Queue one due refresh; persist its next deadline in the same transaction."""

    if not settings.SCHOLAR_AUTO_SYNC_ENABLED:
        return None, False
    now = now or timezone.now()
    interval = timedelta(hours=settings.SCHOLAR_AUTO_SYNC_INTERVAL_HOURS)
    if interval.total_seconds() <= 0:
        raise ValueError("SCHOLAR_AUTO_SYNC_INTERVAL_HOURS must be positive")

    with transaction.atomic():
        SyncSchedule.objects.get_or_create(
            name="automatic", defaults={"next_run_at": now}
        )
        schedule = SyncSchedule.objects.select_for_update().get(name="automatic")
        if schedule.next_run_at > now:
            return None, False
        # A manual/retry run may still be consuming the provider's allowance.
        # Keep the due time unchanged so the next tick can catch up.
        if SyncRun.objects.filter(
            status__in=[SyncRun.Status.PENDING, SyncRun.Status.RUNNING]
        ).exists():
            return None, False

        try:
            get_provider(settings.SCHOLAR_AUTO_SYNC_PROVIDER)
        except ProviderError as exc:
            schedule.error = safe_provider_error(exc)[:1000]
            schedule.save(update_fields=["error"])
            return None, False

        profile_ids = list(Profile.objects.order_by("pk").values_list("pk", flat=True))
        if not profile_ids:
            return None, False
        run, created = queue_sync(
            profile_ids=profile_ids,
            provider_name=settings.SCHOLAR_AUTO_SYNC_PROVIDER,
        )
        # Skip missed slots after downtime, making a single catch-up run.
        missed_intervals = (now - schedule.next_run_at) // interval
        schedule.next_run_at += (missed_intervals + 1) * interval
        schedule.last_run = run
        schedule.error = ""
        schedule.save(update_fields=["next_run_at", "last_run", "error"])
        return run, created
