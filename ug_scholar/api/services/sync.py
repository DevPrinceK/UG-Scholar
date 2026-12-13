import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db import connection
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from celery.exceptions import SoftTimeLimitExceeded

from api.models import Author, Profile, Publication, SyncRun
from api.providers import get_provider
from api.providers.base import (
    ProviderError,
    ProviderRateLimitError,
    ProviderTransientError,
    safe_provider_error,
)
from api.publication_years import parse_publication_year
from api.services.thematic import classify_publication_metadata
from api.services.locking import sync_execution_lock


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _fallback_external_id(article):
    fingerprint = "|".join(
        str(article.get(key) or "").strip().lower()
        for key in ("article_title", "article_year", "article_authors")
    )
    return f"fingerprint:{hashlib.sha256(fingerprint.encode('utf-8')).hexdigest()}"


def _normalized_article(article, provider_name, synced_at, profile=None):
    external_id = (
        article.get("external_id")
        or article.get("article_citation_id")
        or article.get("doi")
        or _fallback_external_id(article)
    )
    provider_topics = article.get("provider_topics") or []
    classification = classify_publication_metadata(
        title=article.get("article_title"),
        journal=article.get("article_publication"),
        provider_topics=provider_topics,
        profiles=[profile] if profile else [],
    )
    return {
        "source": article.get("source") or provider_name,
        "external_id": str(external_id),
        "citation_id": article.get("article_citation_id") or str(external_id),
        "doi": article.get("doi") or None,
        "title": article.get("article_title") or "Untitled work",
        "link": article.get("article_link") or None,
        "year": parse_publication_year(article.get("article_year")),
        "authors": article.get("article_authors") or "",
        "journal": article.get("article_publication") or "",
        "citations": _as_int(article.get("article_cited_by_value")),
        "provider_topics": provider_topics,
        "thematic_area": classification["area"],
        "thematic_confidence": classification["confidence"],
        "thematic_evidence": classification["evidence"],
        "last_synced_at": synced_at,
    }


def _publication_changed(publication, values):
    changed = False
    for field in (
        "citation_id",
        "doi",
        "title",
        "link",
        "year",
        "authors",
        "journal",
        "citations",
        "provider_topics",
        "thematic_area",
        "thematic_confidence",
        "thematic_evidence",
        "last_synced_at",
    ):
        incoming = values[field]
        # An incomplete response can't invalidate a stored year. This also
        # protects legacy 1900 values whose original source year is unknown.
        if field == "year" and incoming is None:
            continue
        if getattr(publication, field) != incoming:
            setattr(publication, field, incoming)
            changed = True
    return changed


@transaction.atomic
def persist_author_data(profile, payload, provider_name):
    """Persist one complete provider response using bounded bulk queries."""

    current_profile = Profile.objects.select_for_update().get(pk=profile.pk)
    if current_profile.scholar_id != profile.scholar_id:
        raise ProviderTransientError(
            "The author's Scholar ID changed during the fetch; retrying with the updated profile."
        )
    profile = current_profile
    synced_at = timezone.now()
    previous_source = profile.data_source
    author_data = payload.get("author_data") or {}
    normalized = {}
    for raw_article in payload.get("author_articles") or []:
        values = _normalized_article(
            raw_article, provider_name, synced_at, profile=profile
        )
        key = (values["source"], values["external_id"])
        if values["year"] is None and key in normalized:
            values["year"] = normalized[key]["year"]
        normalized[key] = values

    manual_fields = set(profile.manual_metadata_fields)
    for field, provider_key in (
        ("name", "name"),
        ("affiliation", "affiliations"),
        ("email", "email"),
        ("orcid", "orcid"),
    ):
        if field not in manual_fields and author_data.get(provider_key):
            setattr(profile, field, author_data[provider_key])
    profile.thumbnail = author_data.get("thumbnail") or profile.thumbnail
    if author_data.get("interests") is not None:
        profile.interests = author_data["interests"]
    if author_data.get("cited_by_table") is not None:
        profile.statistics = author_data["cited_by_table"]
    profile.h_index = _as_int(author_data.get("h_index"))
    profile.i10_index = _as_int(author_data.get("i10_index"))
    profile.provider_citations = _as_int(author_data.get("citations"))
    profile.data_source = provider_name
    profile.source_author_id = (
        author_data.get("source_author_id") or profile.source_author_id
    )
    profile.last_synced_at = synced_at
    profile.sync_error = ""
    profile.save(
        update_fields=[
            "name",
            "affiliation",
            "thumbnail",
            "email",
            "interests",
            "statistics",
            "h_index",
            "i10_index",
            "provider_citations",
            "data_source",
            "source_author_id",
            "orcid",
            "last_synced_at",
            "sync_error",
        ]
    )
    author, _ = Author.objects.get_or_create(profile=profile)

    source_ids = {}
    for source, external_id in normalized:
        source_ids.setdefault(source, []).append(external_id)

    existing = {}
    for source, external_ids in source_ids.items():
        for publication in Publication.objects.filter(
            source=source, external_id__in=external_ids
        ):
            existing[(source, publication.external_id)] = publication

    new_publications = [
        Publication(**values)
        for key, values in normalized.items()
        if key not in existing
    ]
    if new_publications:
        Publication.objects.bulk_create(new_publications, ignore_conflicts=True)

    publications = {}
    for source, external_ids in source_ids.items():
        for publication in Publication.objects.filter(
            source=source, external_id__in=external_ids
        ):
            publications[(source, publication.external_id)] = publication

    changed = []
    for key, publication in publications.items():
        if key in existing and _publication_changed(publication, normalized[key]):
            changed.append(publication)
    if changed:
        Publication.objects.bulk_update(
            changed,
            [
                "citation_id",
                "doi",
                "title",
                "link",
                "year",
                "authors",
                "journal",
                "citations",
                "provider_topics",
                "thematic_area",
                "thematic_confidence",
                "thematic_evidence",
                "last_synced_at",
            ],
        )

    through_model = Author.publications.through
    through_model.objects.bulk_create(
        [
            through_model(author_id=author.pk, publication_id=publication.pk)
            for publication in publications.values()
        ],
        ignore_conflicts=True,
    )

    current_ids = [publication.pk for publication in publications.values()]
    stale_links = through_model.objects.filter(author_id=author.pk)
    if current_ids:
        stale_links = stale_links.exclude(publication_id__in=current_ids)
    stale_links.delete()

    Publication.objects.filter(
        author_entities__isnull=True,
        source__in={previous_source, provider_name},
    ).delete()

    return {
        "publications": len(publications),
        "created": len(new_publications),
        "updated": len(changed),
    }


def sync_profile(profile, provider=None):
    selected_provider = provider or get_provider()
    payload = selected_provider.fetch_author(profile)
    if not payload.get("author_data"):
        raise ProviderError(f"{selected_provider.name} returned no author data")
    return persist_author_data(profile, payload, selected_provider.name)


def queue_sync(
    requested_by=None,
    profile_ids=None,
    provider_name=None,
    retry_of=None,
):
    selected_name = (
        provider_name or settings.SCHOLAR_DATA_PROVIDER
    ).strip().lower()
    normalized_ids = sorted({int(value) for value in (profile_ids or [])})
    if not normalized_ids:
        normalized_ids = list(Profile.objects.order_by("pk").values_list("pk", flat=True))
    existing = SyncRun.objects.filter(
        provider=selected_name,
        status__in=[SyncRun.Status.PENDING, SyncRun.Status.RUNNING],
        profile_ids=normalized_ids,
    ).first()
    if existing:
        from api.tasks import enqueue_sync_run

        transaction.on_commit(lambda: enqueue_sync_run(existing.pk))
        return existing, False
    run = SyncRun.objects.create(
        provider=selected_name,
        profile_ids=normalized_ids,
        requested_by=requested_by if getattr(requested_by, "is_authenticated", False) else None,
        total_profiles=len(normalized_ids) or Profile.objects.count(),
        retry_of=retry_of,
    )
    from api.tasks import enqueue_sync_run

    transaction.on_commit(lambda: enqueue_sync_run(run.pk))
    return run, True


def process_sync_run(run):
    with sync_execution_lock() as acquired:
        if not acquired:
            run.refresh_from_db()
            return run
        try:
            return _process_claimed_sync_run(run)
        except Exception as exc:
            # Change status before releasing the execution lock. A later task
            # must never reset another worker's newly resumed run to PENDING.
            retry_seconds = (
                settings.SERPAPI_RATE_LIMIT_RETRY_SECONDS
                if isinstance(exc, ProviderRateLimitError)
                else settings.SCHOLAR_TRANSIENT_RETRY_SECONDS
            )
            SyncRun.objects.filter(pk=run.pk, status=SyncRun.Status.RUNNING).update(
                status=SyncRun.Status.PENDING,
                error=safe_provider_error(exc)[:10000],
                finished_at=None,
                next_attempt_at=timezone.now() + timedelta(seconds=retry_seconds),
            )
            raise


def _unfinished_profiles(run):
    if run.profile_ids:
        # Slice the immutable target list, not a queryset whose row positions
        # can change if an administrator deletes a completed author.
        remaining_ids = sorted(run.profile_ids)[run.processed_profiles:]
        for offset in range(0, len(remaining_ids), 100):
            batch = remaining_ids[offset:offset + 100]
            profiles = Profile.objects.in_bulk(batch)
            for profile_id in batch:
                yield profiles.get(profile_id)
        return
    # Compatibility for runs queued before target snapshots were introduced.
    yield from Profile.objects.order_by("pk")[run.processed_profiles:].iterator(
        chunk_size=100
    )


def _process_claimed_sync_run(run):
    # A conditional UPDATE is an atomic claim on both SQLite and PostgreSQL.
    # It prevents two web/worker processes that observe the same pending row
    # from fetching and charging the external provider twice.
    claimable_statuses = [SyncRun.Status.PENDING]
    if connection.vendor == "postgresql":
        # The process holds the global execution lock. A RUNNING row without
        # that lock was abandoned by its worker and can resume its checkpoint.
        claimable_statuses.append(SyncRun.Status.RUNNING)
    claimed = SyncRun.objects.filter(
        pk=run.pk,
        status__in=claimable_statuses,
    ).filter(
        Q(next_attempt_at__isnull=True)
        | Q(next_attempt_at__lte=timezone.now())
    ).update(
        status=SyncRun.Status.RUNNING,
        started_at=Coalesce("started_at", timezone.now()),
        finished_at=None,
        error="",
        next_attempt_at=None,
    )
    run.refresh_from_db()
    if not claimed:
        return run

    try:
        provider = get_provider(run.provider)
    except Exception as exc:
        run.status = SyncRun.Status.FAILED
        run.error = safe_provider_error(exc)[:10000]
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "error", "finished_at"])
        return run
    errors = []
    failed_profile_ids = {
        int(profile_id) for profile_id in (run.failed_profile_ids or [])
    }
    for profile in _unfinished_profiles(run):
        if profile is None:
            # A removed target consumes its snapshot slot without a provider call.
            run.processed_profiles += 1
            SyncRun.objects.filter(pk=run.pk).update(
                processed_profiles=run.processed_profiles
            )
            continue
        try:
            result = sync_profile(profile, provider)
            run.updated_publications += result["publications"]
        except (
            ProviderRateLimitError, ProviderTransientError, SoftTimeLimitExceeded
        ) as exc:
            error = safe_provider_error(exc)[:1000]
            Profile.objects.filter(pk=profile.pk).update(sync_error=error)
            run.status = SyncRun.Status.PENDING
            run.error = error
            retry_seconds = (
                settings.SERPAPI_RATE_LIMIT_RETRY_SECONDS
                if isinstance(exc, ProviderRateLimitError)
                else settings.SCHOLAR_TRANSIENT_RETRY_SECONDS
            )
            run.next_attempt_at = timezone.now() + timedelta(
                seconds=retry_seconds
            )
            run.save(update_fields=["status", "error", "next_attempt_at"])
            raise
        except Exception as exc:  # Each author is isolated; the run must continue.
            run.failed_profiles += 1
            failed_profile_ids.add(profile.pk)
            run.failed_profile_ids = sorted(failed_profile_ids)
            error = safe_provider_error(exc)[:1000]
            errors.append(f"{profile.pk}: {error}")
            Profile.objects.filter(pk=profile.pk).update(sync_error=error)
        run.processed_profiles += 1
        SyncRun.objects.filter(pk=run.pk).update(
            processed_profiles=run.processed_profiles,
            updated_publications=run.updated_publications,
            failed_profiles=run.failed_profiles,
            failed_profile_ids=run.failed_profile_ids,
        )

    if run.failed_profiles == 0:
        run.status = SyncRun.Status.SUCCEEDED
    elif run.failed_profiles == run.processed_profiles:
        run.status = SyncRun.Status.FAILED
    else:
        run.status = SyncRun.Status.PARTIAL
    run.error = "\n".join(errors)[-10000:]
    run.finished_at = timezone.now()
    run.next_attempt_at = None
    run.save(
        update_fields=[
            "status",
            "processed_profiles",
            "updated_publications",
            "failed_profiles",
            "failed_profile_ids",
            "error",
            "finished_at",
            "next_attempt_at",
        ]
    )
    return run


def retry_failed_sync(run, requested_by=None):
    """Queue only failures from a completed run that still need attention."""

    failed_ids = sorted(
        Profile.objects.filter(pk__in=(run.failed_profile_ids or []))
        .exclude(sync_error="")
        .values_list("pk", flat=True)
    )
    if not failed_ids:
        return None, False
    return queue_sync(
        requested_by=requested_by,
        profile_ids=failed_ids,
        provider_name=run.provider,
        retry_of=run,
    )


def queue_stale_sync(max_age_hours=168, requested_by=None):
    cutoff = timezone.now() - timedelta(hours=max_age_hours)
    ids = list(
        Profile.objects.filter(
            Q(last_synced_at__isnull=True) | Q(last_synced_at__lt=cutoff)
        ).values_list("pk", flat=True)
    )
    if not ids:
        return None, False
    return queue_sync(requested_by=requested_by, profile_ids=ids)
