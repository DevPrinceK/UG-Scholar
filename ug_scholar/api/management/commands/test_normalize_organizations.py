import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from api.models import Profile


class NormalizeOrganizationsCommandTests(TestCase):
    def payload(self, directory):
        path = Path(directory) / "organizations.json"
        path.write_text(
            json.dumps(
                {
                    "official": {
                        "college": ["COLLEGE OF HUMANITIES"],
                        "school": ["SCHOOL OF ARTS"],
                        "department": ["DEPARTMENT OF HISTORY"],
                    },
                    "aliases": {
                        "college": {},
                        "school": {},
                        "department": {},
                    },
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_normalizes_case_and_department_prefix(self):
        profile = Profile.objects.create(
            scholar_id="normalize-1",
            college="College of Humanities",
            school="School of Arts",
            department="History",
        )
        with TemporaryDirectory() as directory:
            call_command("normalize_organizations", self.payload(directory))

        profile.refresh_from_db()
        self.assertEqual(profile.college, "COLLEGE OF HUMANITIES")
        self.assertEqual(profile.school, "SCHOOL OF ARTS")
        self.assertEqual(profile.department, "DEPARTMENT OF HISTORY")

    def test_dry_run_rolls_back_by_not_writing(self):
        profile = Profile.objects.create(
            scholar_id="normalize-2",
            college="College of Humanities",
            school="School of Arts",
            department="History",
        )
        with TemporaryDirectory() as directory:
            call_command(
                "normalize_organizations",
                self.payload(directory),
                "--dry-run",
            )

        profile.refresh_from_db()
        self.assertEqual(profile.college, "College of Humanities")

    def test_rejects_unmapped_values_without_partial_updates(self):
        profile = Profile.objects.create(
            scholar_id="normalize-3",
            college="College of Humanities",
            school="Unknown School",
            department="History",
        )
        with TemporaryDirectory() as directory:
            with self.assertRaises(CommandError):
                call_command("normalize_organizations", self.payload(directory))

        profile.refresh_from_db()
        self.assertEqual(profile.college, "College of Humanities")
