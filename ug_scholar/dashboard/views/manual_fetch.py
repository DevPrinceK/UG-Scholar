from django.contrib import messages
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.views import View

from api.models import Profile, SyncRun, SyncSchedule
from api.providers import ProviderError, get_provider
from api.services import queue_sync, retry_failed_sync
from ug_scholar.library.decorators import AdministratorsOnly
from ug_scholar.library.utils_functions import log_user_action


PROVIDERS = (
    {
        "value": "openalex",
        "label": "OpenAlex",
        "description": "Open scholarly metadata and citation counts.",
    },
    {
        "value": "google_scholar",
        "label": "SerpAPI (Google Scholar)",
        "description": "Uses the configured paid SerpAPI key.",
    },
)


def recent_sync_runs():
    """Attach a current retryable-failure count to recent runs."""

    runs = list(SyncRun.objects.select_related("requested_by")[:10])
    active_retry_parent_ids = set(
        SyncRun.objects.filter(
            retry_of_id__in=[run.pk for run in runs],
            status__in=[SyncRun.Status.PENDING, SyncRun.Status.RUNNING],
        ).values_list("retry_of_id", flat=True)
    )
    failed_ids = {
        profile_id
        for run in runs
        for profile_id in (run.failed_profile_ids or [])
    }
    currently_failed = set(
        Profile.objects.filter(pk__in=failed_ids)
        .exclude(sync_error="")
        .values_list("pk", flat=True)
    )
    for run in runs:
        run.retry_in_progress = run.pk in active_retry_parent_ids
        run.retryable_profiles = sum(
            profile_id in currently_failed
            for profile_id in (run.failed_profile_ids or [])
        )
    return runs


@method_decorator(AdministratorsOnly, name="dispatch")
class ManualFetchView(View):
    template_name = "pages/manual-fetch.html"

    def get(self, request):
        selected_profile_id = (request.GET.get("profile_id") or "").strip()
        if not selected_profile_id.isdigit():
            selected_profile_id = ""
        return render(
            request,
            self.template_name,
            self._context(selected_profile_id=selected_profile_id),
        )

    def post(self, request):
        provider = (request.POST.get("provider") or "").strip().lower()
        allowed_providers = {option["value"] for option in PROVIDERS}
        if provider not in allowed_providers:
            messages.error(request, "Choose a supported publication provider.")
            return redirect("dashboard:manual_fetch")

        provider_label = next(
            option["label"]
            for option in PROVIDERS
            if option["value"] == provider
        )
        try:
            get_provider(provider)
        except ProviderError as exc:
            log_user_action(
                request.user,
                f"Could not queue {provider_label} publication fetch: {exc}",
            )
            messages.error(
                request,
                f"{provider_label} fetch could not be queued: {exc}.",
            )
            return redirect("dashboard:manual_fetch")

        raw_profile_id = (request.POST.get("profile_id") or "").strip()
        profile_ids = []
        target = "all authors"
        if raw_profile_id:
            try:
                profile = Profile.objects.get(pk=int(raw_profile_id))
            except (TypeError, ValueError, Profile.DoesNotExist):
                messages.error(request, "Choose a valid author profile.")
                return redirect("dashboard:manual_fetch")
            profile_ids = [profile.pk]
            target = profile.name or profile.scholar_id

        run, created = queue_sync(
            requested_by=request.user,
            profile_ids=profile_ids,
            provider_name=provider,
        )
        if created:
            log_user_action(
                request.user,
                f"Queued {provider_label} publication fetch #{run.pk} for {target}",
            )
            messages.success(
                request,
                f"{provider_label} fetch #{run.pk} queued for {target}.",
            )
        else:
            log_user_action(
                request.user,
                f"Reused existing publication fetch #{run.pk} for {target}",
            )
            messages.info(
                request,
                f"Fetch #{run.pk} for {target} is already "
                f"{run.get_status_display().lower()}.",
            )
        return redirect("dashboard:manual_fetch")

    @staticmethod
    def _context(selected_profile_id=""):
        auto_provider = settings.SCHOLAR_AUTO_SYNC_PROVIDER
        auto_provider_label = next(
            (
                provider["label"]
                for provider in PROVIDERS
                if provider["value"] == auto_provider
            ),
            "SerpAPI (Google Scholar)" if auto_provider == "serpapi" else auto_provider,
        )
        return {
            "providers": PROVIDERS,
            "profiles": Profile.objects.only("id", "name", "scholar_id").order_by(
                "name", "scholar_id"
            ),
            "selected_profile_id": selected_profile_id,
            "sync_runs": recent_sync_runs(),
            "auto_sync_enabled": settings.SCHOLAR_AUTO_SYNC_ENABLED,
            "auto_sync_provider": auto_provider_label,
            "auto_sync_interval_hours": settings.SCHOLAR_AUTO_SYNC_INTERVAL_HOURS,
            "auto_sync_schedule": SyncSchedule.objects.select_related("last_run")
            .filter(name="automatic")
            .first(),
        }


@method_decorator(AdministratorsOnly, name="dispatch")
class RetryFailedSyncRunView(View):
    """Queue a continuation containing only a completed run's failures."""

    def post(self, request, run_id):
        run = get_object_or_404(SyncRun, pk=run_id)
        if run.status not in {SyncRun.Status.PARTIAL, SyncRun.Status.FAILED}:
            messages.warning(
                request,
                f"Fetch #{run.pk} has not finished with retryable failures.",
            )
            return redirect("dashboard:manual_fetch")
        if run.retry_runs.filter(
            status__in=[SyncRun.Status.PENDING, SyncRun.Status.RUNNING]
        ).exists():
            messages.info(
                request,
                f"A retry of fetch #{run.pk} is already in progress.",
            )
            return redirect("dashboard:manual_fetch")

        retry_run, created = retry_failed_sync(run, requested_by=request.user)
        if retry_run is None:
            messages.info(
                request,
                f"Fetch #{run.pk} has no failed authors left to retry.",
            )
            return redirect("dashboard:manual_fetch")

        action = "Queued" if created else "Reused"
        log_user_action(
            request.user,
            f"{action} fetch #{retry_run.pk} to retry failures from fetch #{run.pk}",
        )
        messages.success(
            request,
            f"{action} fetch #{retry_run.pk} for "
            f"{retry_run.total_profiles} failed authors from fetch #{run.pk}.",
        )
        return redirect("dashboard:manual_fetch")


@method_decorator(AdministratorsOnly, name="dispatch")
class ManualFetchStatusView(View):
    """Return recent synchronization progress for live admin-page updates."""

    def get(self, request):
        runs = recent_sync_runs()
        return JsonResponse(
            {
                "active": any(
                    run.status
                    in {SyncRun.Status.PENDING, SyncRun.Status.RUNNING}
                    for run in runs
                ),
                "runs": [
                    {
                        "id": run.pk,
                        "status": run.status,
                        "status_label": run.get_status_display(),
                        "processed_profiles": run.processed_profiles,
                        "total_profiles": run.total_profiles,
                        "updated_publications": run.updated_publications,
                        "failed_profiles": run.failed_profiles,
                        "retryable_profiles": run.retryable_profiles,
                        "retry_in_progress": run.retry_in_progress,
                        "error": run.error[:500],
                    }
                    for run in runs
                ],
            }
        )
