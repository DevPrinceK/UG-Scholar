import json
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import Author, Profile


LOCAL_FIELDS = ("name", "rank", "email", "college", "school", "department")


class Command(BaseCommand):
    help = (
        "Import normalized member records without fetching external scholarly "
        "metadata or creating sync runs."
    )

    def add_arguments(self, parser):
        parser.add_argument("payload", type=Path)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and report the changes without committing them.",
        )

    def handle(self, *args, **options):
        payload_path = options["payload"]
        try:
            payload = json.loads(payload_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandError(f"Could not read member payload: {exc}") from exc

        records = payload.get("records")
        if not isinstance(records, list):
            raise CommandError("Member payload must contain a records list.")

        seen = set()
        email_counts = Counter()
        for index, record in enumerate(records, start=1):
            scholar_id = str(record.get("scholar_id") or "").strip()
            if not scholar_id:
                raise CommandError(f"Record {index} has no Scholar ID.")
            if scholar_id in seen:
                raise CommandError(f"Duplicate Scholar ID in payload: {scholar_id}")
            seen.add(scholar_id)
            email = str(record.get("email") or "").strip().casefold()
            if email:
                email_counts[email] += 1
        self.unique_incoming_emails = {
            email for email, count in email_counts.items() if count == 1
        }

        result = {
            "input_records": len(records),
            "created_profiles": 0,
            "updated_profiles": 0,
            "unchanged_profiles": 0,
            "created_authors": 0,
            "matched_by_scholar_id": 0,
            "matched_by_source_author_id": 0,
            "matched_by_email": 0,
            "sync_runs_created": 0,
            "dry_run": bool(options["dry_run"]),
        }

        with transaction.atomic():
            for record in records:
                self._import_record(record, result)
            if options["dry_run"]:
                transaction.set_rollback(True)

        self.stdout.write(json.dumps(result, sort_keys=True))

    def _import_record(self, record, result):
        scholar_id = str(record["scholar_id"]).strip()
        profile = Profile.objects.filter(scholar_id=scholar_id).first()
        match_type = "scholar_id"

        if profile is None:
            profile = Profile.objects.filter(
                data_source="google_scholar", source_author_id=scholar_id
            ).first()
            match_type = "source_author_id"

        if profile is None:
            email = str(record.get("email") or "").strip()
            normalized_email = email.casefold()
            if (
                normalized_email in self.unique_incoming_emails
                and normalized_email != "misrecovery@ug.edu.gh"
            ):
                candidates = list(
                    Profile.objects.filter(email__iexact=email)[:2]
                )
                if len(candidates) == 1:
                    profile = candidates[0]
                    match_type = "email"

        created = profile is None
        if created:
            profile = Profile(
                scholar_id=scholar_id,
                data_source="google_scholar",
                source_author_id=scholar_id,
            )
        else:
            result[f"matched_by_{match_type}"] += 1

        changed = created
        desired = {
            field: (str(record.get(field) or "").strip() or None)
            for field in LOCAL_FIELDS
        }
        if not created and desired["email"] is None:
            desired["email"] = profile.email
        desired.update(
            {
                "scholar_id": scholar_id,
                "data_source": "google_scholar",
                "source_author_id": scholar_id,
            }
        )
        for field, value in desired.items():
            if getattr(profile, field) != value:
                setattr(profile, field, value)
                changed = True

        if changed:
            profile.save()
        if created:
            result["created_profiles"] += 1
        elif changed:
            result["updated_profiles"] += 1
        else:
            result["unchanged_profiles"] += 1

        _, author_created = Author.objects.get_or_create(profile=profile)
        if author_created:
            result["created_authors"] += 1
