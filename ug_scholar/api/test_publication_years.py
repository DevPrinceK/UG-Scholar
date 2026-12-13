from django.test import SimpleTestCase, TestCase

from api.models import Profile, Publication
from api.publication_years import parse_publication_year
from api.services.sync import persist_author_data


class PublicationYearParsingTests(SimpleTestCase):
    def test_year_parsing_does_not_invent_or_truncate_dates(self):
        for invalid in (None, "", "n.d.", 0, -1, True, 2025.5, "2025.5", 10000):
            with self.subTest(invalid=invalid):
                self.assertIsNone(parse_publication_year(invalid))
        for value, year in ((" 2024 ", 2024), (1900, 1900), (1899, 1899)):
            with self.subTest(value=value):
                self.assertEqual(parse_publication_year(value), year)


class PublicationYearSyncTests(TestCase):
    def setUp(self):
        self.profile = Profile.objects.create(scholar_id="year-test", name="Year Test")

    def sync(self, *articles):
        persist_author_data(
            self.profile,
            {"author_data": {"name": "Year Test"}, "author_articles": articles},
            "google_scholar",
        )

    def test_missing_year_is_saved_as_null_and_can_be_filled_later(self):
        article = {"external_id": "one", "article_title": "Undated paper"}
        self.sync(article)
        publication = Publication.objects.get(external_id="one")
        self.assertIsNone(publication.year)

        self.sync({**article, "article_year": "2024"})
        publication.refresh_from_db()
        self.assertEqual(publication.year, 2024)

    def test_refresh_preserves_existing_years_including_1900_when_no_year_is_supplied(self):
        articles = [
            {"external_id": "one", "article_title": "Dated paper", "article_year": 2021},
            {"external_id": "two", "article_title": "Historical paper", "article_year": 1900},
        ]
        self.sync(*articles)
        for year in (None, "", "not reported"):
            self.sync(*({**article, "article_year": year, "article_cited_by_value": 5} for article in articles))
            self.assertEqual(
                list(Publication.objects.order_by("external_id").values_list("year", "citations")),
                [(2021, 5), (1900, 5)],
            )

    def test_undated_duplicate_in_one_response_does_not_erase_the_reported_year(self):
        article = {"external_id": "one", "article_title": "Repeated paper"}
        self.sync({**article, "article_year": 2020}, article)
        self.assertEqual(Publication.objects.get(external_id="one").year, 2020)
