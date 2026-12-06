from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse

from api.models import Author, Profile, Publication


class LinkParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href", ""))


class PresentationRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.profile = Profile.objects.create(
            scholar_id="presentation-test",
            name="Research Author",
            college="COLLEGE OF BASIC & APPLIED SC.",
            school="School of Science & Technology / Research + Innovation",
            department="Department of R&D #1",
            interests=[{"title": "Quality and access to health care"}],
            h_index=12,
            i10_index=24,
        )
        author = Author.objects.create(profile=cls.profile)
        author.publications.add(Publication.objects.create(
            title="Research publication", year=2026, citations=31,
        ))

    def test_organization_links_preserve_the_complete_name_and_statistics(self):
        cases = [
            ("colleges", "college_details", "college", "college", "college"),
            ("faculties", "institution_details", "institution", "school", "institution"),
            ("departments", "department_details", "department", "department", "department"),
        ]
        for listing, details, parameter, field, context_prefix in cases:
            with self.subTest(listing=listing):
                response = self.client.get(reverse(f"dashboard:{listing}"))
                path = reverse(f"dashboard:{details}")
                links = LinkParser(response.content.decode()).links
                href = next(link for link in links if link.startswith(f"{path}?"))
                self.assertEqual(parse_qs(urlsplit(href).query), {
                    parameter: [getattr(self.profile, field)],
                })
                detail = self.client.get(href)
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.context[f"{context_prefix}_total_authors"], 1)
                self.assertEqual(detail.context[f"{context_prefix}_total_publications"], 1)
                self.assertEqual(detail.context[f"{context_prefix}_total_citations"], 31)
                self.assertEqual(detail.context[f"{context_prefix}_h_index"], 12)
                self.assertContains(detail, "Research Author")

    def test_all_chart_pages_load_shared_options_before_chart_creation(self):
        cases = [
            ("index", {}, "thematic-chart.js"),
            ("colleges", {}, "chart-colleges.js"),
            ("college_details", {"college": self.profile.college}, "college-details.js"),
            ("institution_details", {"institution": self.profile.school}, "institution-details.js"),
            ("department_details", {"department": self.profile.department}, "department-details.js"),
        ]
        for page, params, script in cases:
            with self.subTest(page=page):
                response = self.client.get(reverse(f"dashboard:{page}"), params)
                html = response.content.decode()
                self.assertEqual(html.count("/js/highcharts.js"), 1)
                self.assertEqual(html.count("/js/chart-options.js"), 1)
                self.assertLess(html.index("/js/highcharts.js"), html.index("/js/chart-options.js"))
                self.assertLess(html.index("/js/chart-options.js"), html.index(f"/js/{script}"))

    def test_research_interests_use_their_own_high_contrast_badge(self):
        response = self.client.get(reverse("dashboard:author_details", args=[self.profile.pk]))
        self.assertContains(response, '<span class="badge research-interest-badge">Quality and access to health care</span>', html=True)
        self.assertNotContains(response, 'class="badge bg-light text-dark"')

    def test_empty_organization_tables_do_not_use_unsupported_body_colspans(self):
        for page, parameter in [
            ("college_details", "college"),
            ("institution_details", "institution"),
            ("department_details", "department"),
        ]:
            with self.subTest(page=page):
                response = self.client.get(reverse(f"dashboard:{page}"), {parameter: "Unknown"})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "colspan=")
                self.assertContains(response, "emptyTable: 'No Info Available'")
