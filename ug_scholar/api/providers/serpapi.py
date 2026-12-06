import time
from urllib.parse import parse_qsl, urlsplit

import requests
from django.conf import settings

from .base import (
    ProviderError,
    ProviderRateLimitError,
    ProviderTransientError,
    PublicationProvider,
    safe_provider_error,
)


class SerpApiProvider(PublicationProvider):
    name = "google_scholar"

    def __init__(self):
        if not settings.SERPAPI_API_KEY:
            raise ProviderError("SERPAPI_API_KEY is not configured")
        try:
            from serpapi import GoogleSearch
        except ImportError as exc:
            raise ProviderError(
                "Install google-search-results to use the SerpAPI provider"
            ) from exc
        self.search_class = GoogleSearch
        self.minimum_request_interval = (
            settings.SERPAPI_MIN_REQUEST_INTERVAL_SECONDS
        )
        self._last_request_completed_at = None

    def _get_results(self, search, context="request"):
        if self._last_request_completed_at is not None:
            elapsed = time.monotonic() - self._last_request_completed_at
            wait = self.minimum_request_interval - elapsed
            if wait > 0:
                time.sleep(wait)
        try:
            results = search.get_dict()
        except (requests.RequestException, OSError) as exc:
            raise ProviderTransientError(
                f"SerpAPI {context} temporarily unavailable: "
                f"{safe_provider_error(exc)}"
            ) from exc
        self._last_request_completed_at = time.monotonic()
        error = (results or {}).get("error")
        if error:
            normalized = error.lower()
            if "throttled" in normalized or "rate limit" in normalized:
                raise ProviderRateLimitError(f"SerpAPI {context} failed: {error}")
            raise ProviderError(f"SerpAPI {context} failed: {error}")
        if not results:
            raise ProviderError(f"SerpAPI {context} failed: empty response")
        return results

    def fetch_author(self, profile):
        author_id = (
            profile.source_author_id
            if profile.data_source == self.name and profile.source_author_id
            else profile.scholar_id
        )
        search = self.search_class(
            {
                "api_key": settings.SERPAPI_API_KEY,
                "engine": "google_scholar_author",
                "hl": "en",
                "author_id": author_id,
                "num": 100,
            }
        )
        search.timeout = settings.SCHOLAR_HTTP_TIMEOUT
        results = self._get_results(search)

        author = results.get("author") or {}
        cited_by = results.get("cited_by") or {}
        table = cited_by.get("table") or []

        def metric(index, key):
            try:
                return int(table[index][key]["all"])
            except (IndexError, KeyError, TypeError, ValueError):
                return 0

        author_data = {
            "name": author.get("name"),
            "email": author.get("email"),
            "affiliations": author.get("affiliations"),
            "thumbnail": author.get("thumbnail"),
            "interests": author.get("interests") or [],
            "cited_by_table": table,
            "citations": metric(0, "citations"),
            "h_index": metric(1, "h_index"),
            "i10_index": metric(2, "i10_index"),
            "source_author_id": author_id,
            "orcid": profile.orcid,
        }
        articles = []
        seen_pages = set()
        pages = 0
        while results and pages < 1000:
            pages += 1
            for article in results.get("articles", []):
                citation_id = article.get("citation_id")
                articles.append(
                    {
                        "source": self.name,
                        "external_id": citation_id,
                        "doi": None,
                        "article_title": article.get("title") or "Untitled work",
                        "article_link": article.get("link"),
                        "article_year": article.get("year"),
                        "article_citation_id": citation_id,
                        "article_authors": article.get("authors"),
                        "article_publication": article.get("publication"),
                        "article_cited_by_value": (
                            article.get("cited_by") or {}
                        ).get("value"),
                    }
                )
            next_url = (results.get("serpapi_pagination") or {}).get("next")
            if not next_url or next_url in seen_pages:
                break
            seen_pages.add(next_url)
            search.params_dict.update(dict(parse_qsl(urlsplit(next_url).query)))
            results = self._get_results(search, context="pagination")

        return {"author_data": author_data, "author_articles": articles}
