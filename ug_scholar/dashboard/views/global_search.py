from urllib.parse import urlencode

from django.db.models import Count, IntegerField, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.urls import reverse
from django.views import View

from api.models import Profile, Publication
from dashboard.search import (
    build_search_filter,
    normalize_query,
    search_profiles,
    search_publications,
    with_profile_relevance,
    with_publication_relevance,
)


class GlobalSearchView(View):
    """Search publications, authors, and organizational units."""

    template_name = "pages/search-results.html"
    result_limit = 25

    def get(self, request):
        query = normalize_query(request.GET.get("q"))
        context = {
            "global_search_query": query,
            "authors": [],
            "publications": [],
            "organizations": [],
            "author_result_count": 0,
            "publication_result_count": 0,
            "organization_result_count": 0,
            "total_result_count": 0,
        }
        if not query:
            return render(request, self.template_name, context)

        author_results = search_profiles(Profile.objects.all(), query)
        context["author_result_count"] = author_results.count()
        context["authors"] = list(
            with_profile_relevance(author_results, query).annotate(
                publication_count=Count(
                    "author__publications",
                    distinct=True,
                ),
                citation_count=Coalesce(
                    Sum("author__publications__citations"),
                    Value(0),
                    output_field=IntegerField(),
                ),
            )
            .order_by(
                "-search_relevance",
                "-h_index",
                "-citation_count",
                "name",
                "pk",
            )[: self.result_limit]
        )

        publication_results = search_publications(
            Publication.objects.prefetch_related(
                "author_entities__profile"
            ),
            query,
        )
        context["publication_result_count"] = publication_results.count()
        context["publications"] = list(
            with_publication_relevance(publication_results, query).order_by(
                "-search_relevance", "-citations", "-year", "title"
            )[: self.result_limit]
        )

        organizations = []
        organization_types = (
            (
                "College",
                "college",
                "dashboard:college_details",
                "college",
            ),
            (
                "Institute / Centre",
                "school",
                "dashboard:institution_details",
                "institution",
            ),
            (
                "Department",
                "department",
                "dashboard:department_details",
                "department",
            ),
        )
        organization_result_count = 0
        for kind, field, route_name, parameter in organization_types:
            matching_rows = (
                Profile.objects.exclude(**{f"{field}__isnull": True})
                .exclude(**{field: ""})
                .filter(build_search_filter(query, (field,)))
                .values(field)
                .annotate(
                    total_authors=Count("id", distinct=True),
                    total_publications=Count(
                        "author__publications",
                        distinct=True,
                    ),
                )
                .order_by(field)
            )
            organization_result_count += matching_rows.count()
            for row in matching_rows[:10]:
                name = row[field]
                organizations.append(
                    {
                        "kind": kind,
                        "name": name,
                        "total_authors": row["total_authors"],
                        "total_publications": row["total_publications"],
                        "url": (
                            f"{reverse(route_name)}?"
                            f"{urlencode({parameter: name})}"
                        ),
                    }
                )

        context["organizations"] = organizations
        context["organization_result_count"] = organization_result_count
        context["total_result_count"] = (
            context["author_result_count"]
            + context["publication_result_count"]
            + organization_result_count
        )
        return render(request, self.template_name, context)
