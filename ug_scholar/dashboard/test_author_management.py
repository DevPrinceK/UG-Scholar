from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import UserLog
from api.models import Author, Profile, Publication, SyncRun
from api.providers.base import ProviderTransientError
from api.services.sync import persist_author_data


class AuthorOrderTests(TestCase):
    college = "College of Basic & Applied Sciences"
    school = "School of Physical Sciences"
    department = "Department of Chemistry & Materials"

    @classmethod
    def setUpTestData(cls):
        # Each metric must break a different tie, independently of name order.
        for name, papers, h_index in [
            ("Alpha", [500], 5),
            ("Bravo", [300, 200], 5),
            ("Charlie", [300, 200], 10),
            ("Delta", [700], 1),
            ("Echo", [10, 10, 10], 90),
        ]:
            profile = Profile.objects.create(
                name=name, scholar_id=name, rank="Professor", college=cls.college,
                school=cls.school, department=cls.department, h_index=h_index,
            )
            author = Author.objects.create(profile=profile)
            for index, citations in enumerate(papers):
                author.publications.add(Publication.objects.create(
                    title=f"{name} Paper {index}", year=2026, citations=citations,
                ))

    def test_author_lists_use_citations_then_publications_then_h_index(self):
        expected = ["Delta", "Charlie", "Bravo", "Alpha", "Echo"]
        for route, params in [
            ("authors", {}),
            ("authors", {"q": "Professor"}),
            ("college_details", {"college": self.college}),
            ("institution_details", {"institution": self.school, "author-query": "Professor"}),
            ("department_details", {"department": self.department, "author-query": "Professor"}),
        ]:
            with self.subTest(route=route, params=params):
                response = self.client.get(reverse(f"dashboard:{route}"), params)
                self.assertEqual([profile.name for profile in response.context["authors"]], expected)
                if route == "department_details":
                    self.assertEqual([profile.name for profile in response.context["top_department_authors"]], expected)

    def test_department_cells_include_full_name_and_abbreviation_in_search(self):
        for route, params in [
            ("college_details", {"college": self.college}),
            ("institution_details", {"institution": self.school}),
        ]:
            with self.subTest(route=route):
                response = self.client.get(reverse(f"dashboard:{route}"), params)
                self.assertContains(response, 'data-search="Department of Chemistry &amp; Materials DOC&amp;M"')
                self.assertContains(response, "Department%20of%20Chemistry%20%26%20Materials")


class EditAuthorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_user(email="edit-staff@example.com", password=None, is_staff=True)
        cls.viewer = users.create_user(email="edit-viewer@example.com", password=None)
        cls.profile = Profile.objects.create(
            name="Original name", scholar_id="original-id", source_author_id="original-id",
            email="Verified email at example.com", department="Original Department", h_index=15,
        )
        cls.author = Author.objects.create(profile=cls.profile)
        cls.publication = Publication.objects.create(
            title="Original paper", year=2026, external_id="paper-1", citations=15,
        )
        cls.author.publications.add(cls.publication)

    def setUp(self):
        self.detail = reverse("dashboard:author_details", args=[self.profile.pk])
        self.edit = reverse("dashboard:edit_author", args=[self.profile.pk])
        self.form_data = {
            "name": "Corrected name", "scholar_id": "corrected-id", "email": "corrected@example.com",
            "department": "Corrected Department", "rank": "Professor",
        }

    def test_edit_is_hidden_and_denied_for_public_and_non_admin_users(self):
        for user in [None, self.viewer]:
            if user is not None:
                self.client.force_login(user)
            for path in [self.detail, reverse("dashboard:authors")]:
                self.assertNotContains(self.client.get(path), self.edit)
            self.assertRedirects(self.client.get(self.edit), reverse("dashboard:index"))
            self.assertRedirects(self.client.post(self.edit, self.form_data), reverse("dashboard:index"))
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.name, "Original name")

    def test_admin_can_edit_in_place_without_fetching_or_losing_publications(self):
        self.client.force_login(self.admin)
        for path in [self.detail, reverse("dashboard:authors")]:
            self.assertContains(self.client.get(path), self.edit)
        self.assertContains(self.client.get(self.edit), 'value="Original name"')
        response = self.client.post(self.edit, {**self.form_data, "h_index": "999"}, follow=True)
        self.assertRedirects(response, self.detail)
        self.assertContains(response, "Author profile saved.")
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.name, "Corrected name")
        self.assertEqual(self.profile.department, "Corrected Department")
        self.assertEqual(self.profile.scholar_id, "corrected-id")
        self.assertIsNone(self.profile.source_author_id)
        self.assertEqual(self.profile.h_index, 15)
        self.assertEqual(list(self.author.publications.all()), [self.publication])
        self.assertFalse(SyncRun.objects.exists())
        self.assertTrue(UserLog.objects.filter(user=self.admin, action__contains="Updated author profile").exists())

    def test_duplicate_scholar_id_is_rejected_and_errors_stay_on_the_form(self):
        self.client.force_login(self.admin)
        Profile.objects.create(scholar_id="duplicate")
        response = self.client.post(self.edit, {**self.form_data, "scholar_id": "duplicate"})
        self.assertIn("scholar_id", response.context["form"].errors)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.scholar_id, "original-id")

    def test_edit_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(self.edit, self.form_data).status_code, 403)

    def test_provider_refresh_preserves_edits_and_rejects_stale_scholar_id(self):
        self.client.force_login(self.admin)
        self.client.post(self.edit, self.form_data)
        payload = {"author_data": {
            "name": "Provider name", "email": "Provider email", "affiliations": "Provider affiliation", "h_index": 18,
        }}
        with self.assertRaises(ProviderTransientError):
            persist_author_data(self.profile, payload, "google_scholar")
        self.profile.refresh_from_db()
        persist_author_data(self.profile, payload, "google_scholar")
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.name, "Corrected name")
        self.assertEqual(self.profile.email, "corrected@example.com")
        self.assertEqual(self.profile.affiliation, "Provider affiliation")
        self.assertEqual(self.profile.h_index, 18)
