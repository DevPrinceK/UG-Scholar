from django.test import TestCase
from django.urls import reverse

from api.models import Author, Profile, Publication


class PublicationYearPagesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        profile = Profile.objects.create(scholar_id="year-page-author", name="Year Page Author")
        author = Author.objects.create(profile=profile)
        cls.detail = reverse("dashboard:author_details", args=[profile.pk])
        cls.index = reverse("dashboard:publications")
        cls.unknown = Publication.objects.create(title="Paper with missing date", citations=20)
        cls.historic = Publication.objects.create(title="Historic paper", year=1900)
        cls.recent = Publication.objects.create(title="Recent paper", year=2025)
        author.publications.add(cls.unknown, cls.historic, cls.recent)

    def test_year_is_labelled_on_all_publication_result_pages(self):
        pages = [
            (self.index, {}),
            (self.detail, {}),
            (reverse("dashboard:global_search"), {"q": "paper"}),
        ]
        for path, params in pages:
            with self.subTest(path=path):
                response = self.client.get(path, params)
                self.assertContains(response, "<td>Year unknown</td>", html=True)
                self.assertContains(response, "<td>1900</td>", html=True)

    def test_filters_keep_unknown_and_1900_separate(self):
        for path in (self.index, self.detail):
            for year, expected in (("unknown", self.unknown), ("1900", self.historic)):
                with self.subTest(path=path, year=year):
                    response = self.client.get(path, {"year": year})
                    self.assertEqual(list(response.context["publications"]), [expected])
                    self.assertEqual(list(response.context["years"]), [2025, 1900])

    def test_chronological_sort_puts_undated_publications_last_in_both_directions(self):
        for path in (self.index, self.detail):
            for sort, expected in (
                ("newest", [self.recent, self.historic, self.unknown]),
                ("oldest", [self.historic, self.recent, self.unknown]),
            ):
                with self.subTest(path=path, sort=sort):
                    response = self.client.get(path, {"sort": sort})
                    self.assertEqual(list(response.context["publications"]), expected)

    def test_author_chart_excludes_unknown_year_but_totals_include_it(self):
        response = self.client.get(self.detail)
        self.assertEqual([row["year"] for row in response.context["publication_history"]], [1900, 2025])
        stats = response.context["publication_stats"]
        self.assertEqual(stats["total_publications"], 3)
        self.assertEqual(stats["earliest_year"], 1900)
        self.assertEqual(stats["latest_year"], 2025)
