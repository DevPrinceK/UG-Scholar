import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.test import TestCase

from api.models import Author, Profile, SyncRun


class ImportMembersCommandTests(TestCase):
    def run_import(self, records, *args):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "members.json"
            path.write_text(json.dumps({"records": records}), encoding="utf-8")
            call_command("import_members", path, *args)

    def test_import_creates_profiles_and_does_not_queue_sync(self):
        self.run_import(
            [
                {
                    "scholar_id": "abc123AAAAAJ",
                    "name": "ADA AUTHOR",
                    "email": "ada@example.com",
                    "rank": "LECTURER",
                    "college": "OFFICIAL COLLEGE",
                    "school": "OFFICIAL SCHOOL",
                    "department": "OFFICIAL DEPARTMENT",
                }
            ]
        )

        profile = Profile.objects.get(scholar_id="abc123AAAAAJ")
        self.assertEqual(profile.college, "OFFICIAL COLLEGE")
        self.assertTrue(Author.objects.filter(profile=profile).exists())
        self.assertEqual(SyncRun.objects.count(), 0)

    def test_import_updates_local_fields_without_erasing_external_metadata(self):
        profile = Profile.objects.create(
            scholar_id="existingAAAAJ",
            name="Old Name",
            email="old@example.com",
            college="Old College",
            affiliation="Provider affiliation",
            provider_citations=123,
        )
        Author.objects.create(profile=profile)

        self.run_import(
            [
                {
                    "scholar_id": "existingAAAAJ",
                    "name": "OFFICIAL NAME",
                    "email": "official@example.com",
                    "rank": "PROFESSOR",
                    "college": "OFFICIAL COLLEGE",
                    "school": "OFFICIAL SCHOOL",
                    "department": "OFFICIAL DEPARTMENT",
                }
            ]
        )

        profile.refresh_from_db()
        self.assertEqual(profile.name, "OFFICIAL NAME")
        self.assertEqual(profile.email, "official@example.com")
        self.assertEqual(profile.affiliation, "Provider affiliation")
        self.assertEqual(profile.provider_citations, 123)
        self.assertEqual(SyncRun.objects.count(), 0)

    def test_dry_run_rolls_back_changes(self):
        self.run_import(
            [
                {
                    "scholar_id": "dryrunAAAAJ",
                    "name": "DRY RUN",
                    "email": "dry@example.com",
                    "rank": "LECTURER",
                    "college": "COLLEGE",
                    "school": "SCHOOL",
                    "department": "DEPARTMENT",
                }
            ],
            "--dry-run",
        )

        self.assertFalse(Profile.objects.filter(scholar_id="dryrunAAAAJ").exists())
        self.assertEqual(SyncRun.objects.count(), 0)

    def test_unique_email_updates_an_existing_profile_with_a_corrected_id(self):
        profile = Profile.objects.create(
            scholar_id="incorrect-old-id",
            name=None,
            email="member@example.com",
        )
        Author.objects.create(profile=profile)

        self.run_import(
            [
                {
                    "scholar_id": "correctedAAAAJ",
                    "name": "OFFICIAL MEMBER",
                    "email": "member@example.com",
                    "rank": "LECTURER",
                    "college": "COLLEGE",
                    "school": "SCHOOL",
                    "department": "DEPARTMENT",
                }
            ]
        )

        profile.refresh_from_db()
        self.assertEqual(profile.scholar_id, "correctedAAAAJ")
        self.assertEqual(Profile.objects.count(), 1)

    def test_repeated_incoming_email_does_not_merge_different_members(self):
        existing = Profile.objects.create(
            scholar_id="old-id",
            name="Existing",
            email="shared@example.com",
        )
        Author.objects.create(profile=existing)
        base = {
            "email": "shared@example.com",
            "rank": "LECTURER",
            "college": "COLLEGE",
            "school": "SCHOOL",
            "department": "DEPARTMENT",
        }

        self.run_import(
            [
                {**base, "scholar_id": "firstAAAAJ", "name": "FIRST MEMBER"},
                {**base, "scholar_id": "secondAAAAJ", "name": "SECOND MEMBER"},
            ]
        )

        existing.refresh_from_db()
        self.assertEqual(existing.scholar_id, "old-id")
        self.assertEqual(Profile.objects.count(), 3)
