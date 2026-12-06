import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import Profile


FIELDS = ("college", "school", "department")


def canonical_key(value):
    value = unicodedata.normalize("NFKC", str(value or ""))
    value = value.casefold().replace("&", " and ")
    return " ".join(re.findall(r"[a-z0-9]+", value))


class Command(BaseCommand):
    help = "Normalize profile College, School and Department values to an official list."

    def add_arguments(self, parser):
        parser.add_argument("payload", type=Path)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and report changes without updating profiles.",
        )

    def handle(self, *args, **options):
        try:
            payload = json.loads(options["payload"].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandError(f"Could not read organization payload: {exc}") from exc

        official = payload.get("official", {})
        aliases = payload.get("aliases", {})
        resolvers = {
            field: self._build_resolver(
                field,
                official.get(field, []),
                aliases.get(field, {}),
            )
            for field in FIELDS
        }

        profiles = list(Profile.objects.all().order_by("pk"))
        changed_profiles = []
        field_changes = Counter()
        mapping_counts = defaultdict(Counter)
        unresolved = []

        for profile in profiles:
            changed = False
            for field in FIELDS:
                current = getattr(profile, field)
                key = canonical_key(current)
                target = resolvers[field].get(key)
                if target is None:
                    unresolved.append(
                        {
                            "profile_id": profile.pk,
                            "field": field,
                            "value": current,
                        }
                    )
                    continue
                if current != target:
                    setattr(profile, field, target)
                    field_changes[field] += 1
                    mapping_counts[field][f"{current} -> {target}"] += 1
                    changed = True
            if changed:
                changed_profiles.append(profile)

        if unresolved:
            preview = json.dumps(unresolved[:20], ensure_ascii=False)
            raise CommandError(
                f"{len(unresolved)} organization values could not be mapped: {preview}"
            )

        if not options["dry_run"]:
            with transaction.atomic():
                Profile.objects.bulk_update(
                    changed_profiles,
                    list(FIELDS),
                    batch_size=500,
                )

        result = {
            "profiles_checked": len(profiles),
            "profiles_changed": len(changed_profiles),
            "field_changes": dict(field_changes),
            "mapping_counts": {
                field: dict(counts) for field, counts in mapping_counts.items()
            },
            "unresolved_values": 0,
            "dry_run": bool(options["dry_run"]),
        }
        self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))

    def _build_resolver(self, field, official_values, aliases):
        if not official_values:
            raise CommandError(f"No official {field} values were supplied.")

        candidates = defaultdict(set)
        for value in official_values:
            value = str(value).strip()
            candidates[canonical_key(value)].add(value)
            if field == "department" and value.startswith("DEPARTMENT OF "):
                candidates[canonical_key(value.removeprefix("DEPARTMENT OF "))].add(
                    value
                )
            if field == "department" and value.endswith(" SECRETARIAT"):
                candidates[canonical_key(value.removesuffix(" SECRETARIAT"))].add(
                    value
                )

        resolver = {
            key: next(iter(values))
            for key, values in candidates.items()
            if len(values) == 1
        }
        official_set = set(official_values)
        for source, target in aliases.items():
            if target not in official_set:
                raise CommandError(
                    f"Alias target is not an official {field} value: {target}"
                )
            resolver[canonical_key(source)] = target
        return resolver
