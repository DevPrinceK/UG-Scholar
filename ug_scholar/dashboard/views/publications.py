from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.views import View

from api.models import Publication, SyncRun
from api.services import queue_sync
from dashboard.publication_years import YEAR_NEWEST, YEAR_OLDEST, filter_publication_year
from dashboard.search import (
    normalize_query,
    pagination_query,
    search_publications,
    with_publication_relevance,
)
from ug_scholar.library.decorators import AdministratorsOnly


class PublicationsView(View):
    template_name = "pages/publications.html"

    SORT_OPTIONS = {
        "relevance": ("-search_relevance", "-citations", YEAR_NEWEST, "title"),
        "citations": ("-citations", YEAR_NEWEST, "title"),
        "newest": (YEAR_NEWEST, "-citations", "title"),
        "oldest": (YEAR_OLDEST, "title"),
        "title": ("title", YEAR_NEWEST),
    }

    def get(self, request):
        query = normalize_query(request.GET.get("q"))
        selected_area = (request.GET.get("thematic_area") or "").strip()
        default_sort = "relevance" if query else "newest"
        sort = request.GET.get("sort", default_sort)
        if sort not in self.SORT_OPTIONS:
            sort = default_sort

        publications = Publication.objects.prefetch_related(
            "author_entities__profile"
        )
        if query:
            publications = with_publication_relevance(
                search_publications(publications, query), query
            )
        elif sort == "relevance":
            sort = "newest"
        publications, selected_year = filter_publication_year(
            publications, request.GET.get("year")
        )
        if selected_area:
            publications = publications.filter(thematic_area=selected_area)
        publications = publications.order_by(*self.SORT_OPTIONS[sort])

        page = Paginator(publications, 50).get_page(request.GET.get("page"))
        facets = list(
            Publication.objects.order_by().values_list("year", "thematic_area").distinct()
        )
        context = {
            "publications": page,
            "page_obj": page,
            "query": query,
            "result_count": page.paginator.count,
            "selected_year": selected_year,
            "selected_area": selected_area,
            "sort": sort,
            "years": sorted({year for year, _ in facets if year is not None}, reverse=True),
            "thematic_areas": sorted(
                {area for _, area in facets if area}
            ),
            "pagination_query": pagination_query(request),
            "latest_sync": SyncRun.objects.first(),
        }
        return render(request, self.template_name, context)


class RefreshPublicationsView(View):
    """Queue a refresh and immediately return control to the browser."""

    @AdministratorsOnly
    def post(self, request):
        run, created = queue_sync(requested_by=request.user)
        if created:
            messages.success(
                request,
                f"Refresh #{run.pk} queued. A background worker will process it.",
            )
        else:
            messages.info(
                request,
                f"Refresh #{run.pk} is already {run.get_status_display().lower()}.",
            )
        return redirect("dashboard:publications")
