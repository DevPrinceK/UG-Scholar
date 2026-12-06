from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import UserLog
from api.models import Author, Profile, Publication, SyncRun
from dashboard.views.authors import AuthorsView
from dashboard.views.publications import PublicationsView


class ListPerformanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for index in range(5):
            profile = Profile.objects.create(
                scholar_id=f"scholar-{index}", name=f"Author {index}"
            )
            author = Author.objects.create(profile=profile)
            publication = Publication.objects.create(
                title=f"Paper {index}",
                year=2025,
                source="openalex",
                external_id=f"W{index}",
                citations=index,
            )
            author.publications.add(publication)

    def _request(self, path):
        request = RequestFactory().get(path)
        request.user = AnonymousUser()
        return request

    def test_author_list_uses_bounded_queries(self):
        with CaptureQueriesContext(connection) as queries:
            response = AuthorsView.as_view()(self._request("/authors/"))
            response.content
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 3)

    def test_publication_list_uses_bounded_queries(self):
        with CaptureQueriesContext(connection) as queries:
            response = PublicationsView.as_view()(
                self._request("/publications/")
            )
            response.content
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 6)


class ManualFetchTests(TestCase):
    def setUp(self):
        self.profile = Profile.objects.create(
            scholar_id="fetch-author", name="Fetch Author"
        )
        self.staff = get_user_model().objects.create_user(
            email="staff@example.com",
            password="password",
            is_staff=True,
        )

    def test_manual_fetch_requires_an_administrator(self):
        response = self.client.get(reverse("dashboard:manual_fetch"))
        self.assertRedirects(response, reverse("dashboard:index"))

    def test_staff_can_choose_provider_and_author(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("dashboard:manual_fetch"),
            {
                "provider": "openalex",
                "profile_id": str(self.profile.pk),
            },
        )
        self.assertRedirects(response, reverse("dashboard:manual_fetch"))
        run = SyncRun.objects.get()
        self.assertEqual(run.provider, "openalex")
        self.assertEqual(run.profile_ids, [self.profile.pk])
        self.assertEqual(run.requested_by, self.staff)

    def test_manual_fetch_query_preselects_an_author(self):
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("dashboard:manual_fetch"),
            {"profile_id": self.profile.pk},
        )

        self.assertContains(
            response,
            f'<option value="{self.profile.pk}" selected>',
        )

    @override_settings(SERPAPI_API_KEY="")
    def test_unconfigured_serpapi_is_selectable_but_fails_gracefully(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse("dashboard:manual_fetch"))
        self.assertContains(page, 'value="google_scholar"')
        self.assertNotContains(page, 'value="google_scholar" disabled')

        response = self.client.post(
            reverse("dashboard:manual_fetch"),
            {"provider": "google_scholar"},
            follow=True,
        )
        self.assertRedirects(
            response,
            reverse("dashboard:manual_fetch"),
            status_code=302,
            target_status_code=200,
        )
        self.assertContains(
            response,
            "SERPAPI_API_KEY is not configured",
        )
        self.assertFalse(SyncRun.objects.exists())

    @override_settings(SERPAPI_API_KEY="test-key")
    @patch("dashboard.views.manual_fetch.get_provider")
    def test_configured_serpapi_fetch_can_be_queued(self, get_provider):
        self.client.force_login(self.staff)

        response = self.client.post(
            reverse("dashboard:manual_fetch"),
            {
                "provider": "google_scholar",
                "profile_id": str(self.profile.pk),
            },
        )

        self.assertRedirects(response, reverse("dashboard:manual_fetch"))
        run = SyncRun.objects.get()
        get_provider.assert_called_once_with("google_scholar")
        self.assertEqual(run.provider, "google_scholar")
        self.assertEqual(run.profile_ids, [self.profile.pk])

    def test_admin_sidebar_places_manual_fetch_between_accounts_and_logs(self):
        self.client.force_login(self.staff)
        content = self.client.get(reverse("dashboard:index")).content.decode()
        administrators = content.index(reverse("dashboard:administrators"))
        manual_fetch = content.index(reverse("dashboard:manual_fetch"))
        logs = content.index(reverse("dashboard:logs"))
        self.assertLess(administrators, manual_fetch)
        self.assertLess(manual_fetch, logs)

    def test_manual_fetch_page_live_polls_run_status(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("dashboard:manual_fetch"))

        self.assertContains(
            response,
            reverse("dashboard:manual_fetch_status"),
        )
        self.assertContains(response, "pollFetchStatus")

    def test_staff_can_read_live_fetch_progress(self):
        run = SyncRun.objects.create(
            provider="openalex",
            total_profiles=267,
            processed_profiles=12,
            updated_publications=34,
            requested_by=self.staff,
        )
        self.client.force_login(self.staff)

        response = self.client.get(reverse("dashboard:manual_fetch_status"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["active"])
        self.assertEqual(payload["runs"][0]["id"], run.pk)
        self.assertEqual(payload["runs"][0]["processed_profiles"], 12)
        self.assertEqual(payload["runs"][0]["updated_publications"], 34)

    @patch("api.tasks.process_sync_run_task.delay")
    def test_staff_can_retry_only_profiles_that_are_still_failed(self, delay):
        self.client.force_login(self.staff)
        failed_profile = Profile.objects.create(
            scholar_id="failed-author",
            name="Failed Author",
            sync_error="Temporary provider error",
        )
        run = SyncRun.objects.create(
            provider="google_scholar",
            status=SyncRun.Status.PARTIAL,
            profile_ids=[self.profile.pk, failed_profile.pk],
            total_profiles=2,
            processed_profiles=2,
            failed_profiles=1,
            failed_profile_ids=[self.profile.pk, failed_profile.pk],
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("dashboard:retry_failed_fetch", args=[run.pk])
            )

        self.assertRedirects(response, reverse("dashboard:manual_fetch"))
        retry_run = SyncRun.objects.exclude(pk=run.pk).get()
        self.assertEqual(retry_run.profile_ids, [failed_profile.pk])
        self.assertEqual(retry_run.retry_of, run)
        delay.assert_called_once_with(retry_run.pk)

    @patch("api.tasks.process_sync_run_task.delay")
    def test_staff_cannot_duplicate_an_active_retry(self, delay):
        self.client.force_login(self.staff)
        self.profile.sync_error = "Temporary provider error"
        self.profile.save(update_fields=["sync_error"])
        original = SyncRun.objects.create(
            provider="google_scholar",
            status=SyncRun.Status.PARTIAL,
            total_profiles=1,
            processed_profiles=1,
            failed_profiles=1,
            failed_profile_ids=[self.profile.pk],
        )
        SyncRun.objects.create(
            provider="google_scholar",
            status=SyncRun.Status.RUNNING,
            profile_ids=[self.profile.pk],
            total_profiles=1,
            retry_of=original,
        )

        response = self.client.post(
            reverse("dashboard:retry_failed_fetch", args=[original.pk]),
            follow=True,
        )

        self.assertContains(response, "already in progress")
        self.assertEqual(SyncRun.objects.count(), 2)
        delay.assert_not_called()

    def test_missing_stored_avatar_has_a_static_fallback(self):
        self.staff.profile_picture.name = "profile_pictures/missing-avatar.png"
        self.staff.save(update_fields=["profile_picture"])
        self.client.force_login(self.staff)
        response = self.client.get(reverse("dashboard:index"))
        self.assertContains(response, self.staff.profile_picture.url)
        self.assertContains(
            response,
            "this.src='/static/dashboard/assets/images/app/google-scholar.png'",
        )


class LogsViewTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            email="log-admin@example.com",
            password="password",
            is_staff=True,
        )
        self.client.force_login(self.staff)

    def _create_log_at(self, action, created_at):
        log = UserLog.objects.create(user=self.staff, action=action)
        UserLog.objects.filter(pk=log.pk).update(created_at=created_at)
        return log

    def test_logs_are_ordered_most_recent_first(self):
        now = timezone.now()
        self._create_log_at("Older action", now - timedelta(days=2))
        self._create_log_at("Newer action", now - timedelta(days=1))

        response = self.client.get(reverse("dashboard:logs"))

        content = response.content.decode()
        self.assertLess(content.index("Newer action"), content.index("Older action"))
        self.assertContains(response, "order: [[2, 'desc']]")

    def test_logs_can_be_filtered_by_created_date_range(self):
        today = timezone.localdate()
        included_date = today - timedelta(days=3)
        excluded_date = today - timedelta(days=8)
        self._create_log_at(
            "Included action",
            timezone.now() - timedelta(days=3),
        )
        self._create_log_at(
            "Excluded action",
            timezone.now() - timedelta(days=8),
        )

        response = self.client.get(
            reverse("dashboard:logs"),
            {
                "created_from": included_date.isoformat(),
                "created_to": included_date.isoformat(),
            },
        )

        self.assertContains(response, "Included action")
        self.assertNotContains(response, "Excluded action")
        self.assertContains(response, included_date.isoformat())


class DashboardThematicChartTests(TestCase):
    def test_dashboard_uses_stored_thematic_counts_not_demo_values(self):
        Publication.objects.create(
            title="A clinical study",
            year=2025,
            source="openalex",
            external_id="W-health",
            thematic_area="Health Sciences",
        )
        response = self.client.get(reverse("dashboard:index"))
        self.assertContains(
            response,
            '&quot;name&quot;: &quot;Health Sciences&quot;, '
            '&quot;count&quot;: 1',
        )
        self.assertNotContains(response, 'style="overflow-y: scroll;"')
        self.assertNotContains(response, 'class="product-list ')


class DashboardCollegeBreakdownTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for college, publication_count, citations in (
            ("College with fewer publications", 1, 100),
            ("College with more publications", 2, 10),
        ):
            profile = Profile.objects.create(
                scholar_id=college,
                name=college,
                college=college,
            )
            author = Author.objects.create(profile=profile)
            for index in range(publication_count):
                publication = Publication.objects.create(
                    title=f"{college} paper {index}",
                    year=2025,
                    source="openalex",
                    external_id=f"{college}-{index}",
                    citations=citations,
                )
                author.publications.add(publication)

    def test_breakdown_cards_use_external_labels_and_rank_values(self):
        response = self.client.get(reverse("dashboard:index"))

        self.assertContains(response, "Publications by College")
        self.assertContains(response, "Citations by College")
        self.assertContains(response, 'class="dashboard-breakdown__value"')
        self.assertNotContains(response, 'style="height: 29px;"')

        publication_rows = response.context["college_publications"]
        citation_rows = response.context["college_citations"]
        self.assertEqual(
            publication_rows[0]["college"],
            "College with more publications",
        )
        self.assertEqual(
            citation_rows[0]["college"],
            "College with fewer publications",
        )


class GlobalSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        profile = Profile.objects.create(
            scholar_id="ada-scholar-id",
            name="Ada Lovelace",
            email="ada@example.com",
            affiliation="University of Ghana",
            college="College of Basic and Applied Sciences",
            school="School of Physical and Mathematical Sciences",
            department="Department of Computer Science",
            rank="Professor",
            h_index=42,
        )
        author = Author.objects.create(profile=profile)
        publication = Publication.objects.create(
            title="Machine learning for malaria diagnosis",
            year=2025,
            source="openalex",
            external_id="W-MALARIA",
            doi="10.1000/malaria",
            authors="Ada Lovelace and Grace Hopper",
            journal="Journal of Medical Informatics",
            citations=123,
            thematic_area="Health Sciences",
        )
        author.publications.add(publication)

    def test_header_search_submits_to_global_search(self):
        response = self.client.get(reverse("dashboard:index"))

        self.assertContains(
            response,
            f'action="{reverse("dashboard:global_search")}"',
        )
        self.assertContains(response, 'name="q"')

    def test_search_finds_publications_by_title(self):
        response = self.client.get(
            reverse("dashboard:global_search"),
            {"q": "malaria"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Machine learning for malaria diagnosis")
        self.assertContains(response, "123")

    def test_search_finds_authors_and_organizational_units(self):
        author_response = self.client.get(
            reverse("dashboard:global_search"),
            {"q": "Ada Lovelace"},
        )
        organization_response = self.client.get(
            reverse("dashboard:global_search"),
            {"q": "Computer Science"},
        )

        self.assertContains(author_response, "Ada Lovelace")
        self.assertContains(organization_response, "Department of Computer Science")
        self.assertContains(
            organization_response,
            reverse("dashboard:department_details"),
        )

    def test_search_finds_publications_by_year(self):
        response = self.client.get(
            reverse("dashboard:global_search"),
            {"q": "2025"},
        )

        self.assertContains(response, "Machine learning for malaria diagnosis")

    def test_multi_term_search_can_match_different_publication_fields(self):
        response = self.client.get(
            reverse("dashboard:global_search"),
            {"q": "Ada diagnosis"},
        )

        self.assertContains(response, "Machine learning for malaria diagnosis")

    def test_global_author_result_links_to_internal_profile(self):
        profile = Profile.objects.get(scholar_id="ada-scholar-id")
        response = self.client.get(
            reverse("dashboard:global_search"),
            {"q": "Ada Lovelace"},
        )

        self.assertContains(
            response,
            reverse("dashboard:author_details", args=[profile.pk]),
        )


class AuthorDetailsAndRankingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.high_h = cls._author_with_publication(
            "High H-index",
            "high-h",
            h_index=40,
            citations=20,
            title="Computational biology methods",
        )
        cls.high_citations = cls._author_with_publication(
            "High Citations",
            "high-citations",
            h_index=20,
            citations=500,
            title="Machine learning diagnosis",
        )
        cls.low_citations = cls._author_with_publication(
            "Lower Citations",
            "low-citations",
            h_index=20,
            citations=50,
            title="Health policy analysis",
        )

    @staticmethod
    def _author_with_publication(name, scholar_id, h_index, citations, title):
        profile = Profile.objects.create(
            name=name,
            scholar_id=scholar_id,
            h_index=h_index,
            i10_index=10,
            email=f"{scholar_id}@example.com",
            college="College of Health Sciences",
            school="School of Medicine and Dentistry",
            department="Department of Research",
            rank="Professor",
            orcid=f"0000-0000-0000-{h_index:04d}",
        )
        author = Author.objects.create(profile=profile)
        publication = Publication.objects.create(
            title=title,
            year=2025,
            source="openalex",
            external_id=f"work-{scholar_id}",
            citations=citations,
            journal="Journal of Research",
            thematic_area="Health Sciences",
        )
        author.publications.add(publication)
        return profile

    def test_author_page_links_to_internal_details(self):
        response = self.client.get(reverse("dashboard:authors"))
        internal_url = reverse(
            "dashboard:author_details", args=[self.high_h.pk]
        )

        self.assertContains(response, f'href="{internal_url}"')
        self.assertNotContains(
            response,
            f'href="https://scholar.google.com/citations?hl=en&amp;user={self.high_h.scholar_id}"',
        )

    def test_author_details_include_profile_publications_and_statistics(self):
        response = self.client.get(
            reverse("dashboard:author_details", args=[self.high_citations.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "High Citations")
        self.assertContains(response, "Machine learning diagnosis")
        self.assertContains(response, "Publication activity")
        self.assertContains(response, "500")
        self.assertEqual(
            response.context["publication_stats"]["total_citations"], 500
        )

    def test_staff_author_profile_has_preselected_manual_fetch_link(self):
        staff = get_user_model().objects.create_user(
            email="profile-admin@example.com",
            password="password",
            is_staff=True,
        )
        self.client.force_login(staff)

        response = self.client.get(
            reverse("dashboard:author_details", args=[self.high_citations.pk])
        )

        self.assertContains(
            response,
            f'{reverse("dashboard:manual_fetch")}?profile_id={self.high_citations.pk}',
        )
        self.assertContains(response, "bx-cloud-download")

    def test_public_author_profile_does_not_show_manual_fetch(self):
        response = self.client.get(
            reverse("dashboard:author_details", args=[self.high_citations.pk])
        )

        self.assertNotContains(
            response,
            f'{reverse("dashboard:manual_fetch")}?profile_id={self.high_citations.pk}',
        )

    def test_author_page_searches_multiple_profile_fields(self):
        response = self.client.get(
            reverse("dashboard:authors"),
            {"q": "High Research"},
        )

        self.assertContains(response, "High H-index")
        self.assertContains(response, "High Citations")

    def test_publication_page_searches_linked_author_and_title(self):
        response = self.client.get(
            reverse("dashboard:publications"),
            {"q": "Citations diagnosis", "year": "2025"},
        )

        self.assertContains(response, "Machine learning diagnosis")
        self.assertContains(
            response,
            reverse(
                "dashboard:author_details", args=[self.high_citations.pk]
            ),
        )

    def test_top_authors_rank_by_h_index_then_citations(self):
        response = self.client.get(reverse("dashboard:index"))
        ranked = [author.profile for author in response.context["top_10_authors"]]

        self.assertEqual(
            ranked,
            [self.high_h, self.high_citations, self.low_citations],
        )
