import csv
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, FloatField, IntegerField, Max, Min, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.html import strip_tags
from django.views import View

from api.models import Author, Profile, Publication
from api.services import queue_sync
from dashboard.author_ordering import AUTHOR_RANKING, with_author_counts
from dashboard.forms import AuthorEditForm, AuthorProfileForm
from dashboard.publication_years import YEAR_NEWEST, YEAR_OLDEST, filter_publication_year
from dashboard.search import (
    normalize_query,
    pagination_query,
    search_profiles,
    search_publications,
    with_publication_relevance,
)
from ug_scholar.library.constants import UG, SampleAuthorData
from ug_scholar.library.decorators import AdministratorsOnly
from ug_scholar.library.utils_functions import get_author_ids, log_user_action


class AuthorsView(View):
    template_name = "pages/authors.html"

    SORT_OPTIONS = {
        "name": ("name", "pk"),
        "citations": AUTHOR_RANKING,
        "publications": ("-publication_count", "-citation_count", "-h_index", "name", "pk"),
        "h_index": ("-h_index", "-citation_count", "-publication_count", "name", "pk"),
    }

    @staticmethod
    def _organization_values():
        values = {"college": set(), "school": set(), "department": set()}
        for college, school, department in Profile.objects.values_list(
            "college", "school", "department"
        ):
            if college:
                values["college"].add(college)
            if school:
                values["school"].add(school)
            if department:
                values["department"].add(department)
        return {field: sorted(items) for field, items in values.items()}

    def get(self, request):
        ug = UG()
        organization_values = self._organization_values()
        query = normalize_query(request.GET.get("q"))
        default_sort = "citations"
        sort = request.GET.get("sort", default_sort)
        if sort not in self.SORT_OPTIONS:
            sort = default_sort
        authors = with_author_counts(Profile.objects.all())
        if query:
            authors = search_profiles(authors, query)
        authors = authors.order_by(*self.SORT_OPTIONS[sort])
        page = Paginator(authors, 50).get_page(request.GET.get("page"))
        context = {
            "authors": page,
            "page_obj": page,
            "query": query,
            "sort": sort,
            "result_count": page.paginator.count,
            "pagination_query": pagination_query(request),
            "colleges": organization_values["college"],
            "schools": organization_values["school"],
            "departments": organization_values["department"],
            "ranks": ug.get_ranks(),
        }
        return render(request, self.template_name, context)


class AuthorDetailsView(View):
    template_name = "pages/author-details.html"

    SORT_OPTIONS = {
        "citations": ("-citations", YEAR_NEWEST, "title"),
        "newest": (YEAR_NEWEST, "-citations", "title"),
        "oldest": (YEAR_OLDEST, "title"),
        "title": ("title", YEAR_NEWEST),
        "relevance": ("-search_relevance", "-citations", YEAR_NEWEST, "title"),
    }

    def get(self, request, pk):
        profile = get_object_or_404(Profile, pk=pk)
        interests = []
        for interest in profile.interests or []:
            if isinstance(interest, dict):
                label = interest.get("title") or interest.get("name")
            else:
                label = str(interest)
            if label:
                interests.append(label)
        orcid_value = (profile.orcid or "").strip()
        orcid_display = orcid_value.rstrip("/").rsplit("/", 1)[-1]
        orcid_url = (
            orcid_value
            if orcid_value.startswith(("http://", "https://"))
            else f"https://orcid.org/{orcid_value}"
            if orcid_value
            else ""
        )
        all_publications = Publication.objects.filter(
            author_entities__profile=profile
        ).distinct()
        publication_stats = all_publications.aggregate(
            total_publications=Count("id"),
            total_citations=Coalesce(
                Sum("citations"), Value(0), output_field=IntegerField()
            ),
            average_citations=Coalesce(
                Avg("citations"), Value(0.0), output_field=FloatField()
            ),
            highest_citations=Coalesce(
                Max("citations"), Value(0), output_field=IntegerField()
            ),
            earliest_year=Min("year"),
            latest_year=Max("year"),
        )
        publication_history = list(
            all_publications.filter(year__isnull=False).values("year")
            .annotate(
                publications=Count("id"),
                citations=Coalesce(
                    Sum("citations"), Value(0), output_field=IntegerField()
                ),
            )
            .order_by("year")
        )

        query = normalize_query(request.GET.get("q"))
        default_sort = "relevance" if query else "citations"
        sort = request.GET.get("sort", default_sort)
        if sort not in self.SORT_OPTIONS:
            sort = default_sort

        publications = all_publications.prefetch_related(
            "author_entities__profile"
        )
        if query:
            publications = with_publication_relevance(
                search_publications(publications, query), query
            )
        elif sort == "relevance":
            sort = "citations"
        publications, selected_year = filter_publication_year(
            publications, request.GET.get("year")
        )
        publications = publications.order_by(*self.SORT_OPTIONS[sort])
        page = Paginator(publications, 25).get_page(request.GET.get("page"))

        return render(
            request,
            self.template_name,
            {
                "profile": profile,
                "interests": interests,
                "provider_label": profile.data_source.replace("_", " ").title(),
                "orcid_display": orcid_display,
                "orcid_url": orcid_url,
                "publication_stats": publication_stats,
                "publication_history": publication_history,
                "publications": page,
                "page_obj": page,
                "query": query,
                "selected_year": selected_year,
                "sort": sort,
                "result_count": page.paginator.count,
                "years": all_publications.filter(year__isnull=False).order_by("-year")
                .values_list("year", flat=True)
                .distinct(),
                "pagination_query": pagination_query(request),
            },
        )


class CreateUpdateAuthorView(View):
    @method_decorator(AdministratorsOnly)
    def get(self, request):
        log_user_action(request.user, "Tried to access author form using get request")
        return redirect("dashboard:authors")

    @method_decorator(AdministratorsOnly)
    def post(self, request):
        user = request.user
        scholar_id = (request.POST.get("scholar_id") or "").strip()
        if Profile.objects.filter(scholar_id=scholar_id).exists():
            log_user_action(
                user, "Tried to create author profile with an existing scholar id"
            )
            messages.info(request, "Author Profile Already Exists")
            return redirect("dashboard:authors")

        form = AuthorProfileForm(request.POST)
        if form.is_valid():
            profile = form.save()
            Author.objects.get_or_create(profile=profile)
            run, _ = queue_sync(requested_by=user, profile_ids=[profile.pk])
            log_user_action(user, f"Created author profile: {profile}")
            messages.success(
                request,
                f"Author created. Metadata refresh #{run.pk} has been queued.",
            )
            return redirect("dashboard:authors")

        for field, error in form.errors.items():
            message = f"{field.title()}: {strip_tags(error)}"
            log_user_action(user, f"Author form error: {message}")
            messages.info(request, message)
        return HttpResponseRedirect(request.META.get("HTTP_REFERER", "/authors/"))


@method_decorator(AdministratorsOnly, name="dispatch")
class EditAuthorView(View):
    template_name = "pages/edit-author.html"

    def get(self, request, pk):
        profile = get_object_or_404(Profile, pk=pk)
        return self._render(request, profile, AuthorEditForm(instance=profile))

    @transaction.atomic
    def post(self, request, pk):
        profile = get_object_or_404(Profile.objects.select_for_update(), pk=pk)
        form = AuthorEditForm(request.POST, instance=profile)
        if not form.is_valid():
            return self._render(request, profile, form)
        if form.changed_data:
            form.save()
            log_user_action(request.user, f"Updated author profile #{profile.pk}")
        messages.success(request, "Author profile saved.")
        return redirect("dashboard:author_details", pk=profile.pk)

    def _render(self, request, profile, form):
        return render(request, self.template_name, {"profile": profile, "form": form})


class BulkUploadAuthorView(View):
    @method_decorator(AdministratorsOnly)
    def get(self, request):
        log_user_action(
            request.user, "Tried to access bulk upload author form using get request"
        )
        return redirect("dashboard:authors")

    @method_decorator(AdministratorsOnly)
    def post(self, request):
        authors_only = request.POST.get("authors_only") == "on"
        csv_file = request.FILES.get("csv_file")
        if not csv_file:
            messages.info(request, "Please choose a CSV file.")
            return redirect("dashboard:authors")
        try:
            infos = get_author_ids(csv_file)
        except Exception as exc:
            messages.info(request, f"Could not read CSV: {exc}")
            return redirect("dashboard:authors")

        profile_ids = []
        for info in infos:
            defaults = {
                key: info.get(key) or None
                for key in ("name", "rank", "email", "college", "school", "department")
            }
            profile, _ = Profile.objects.update_or_create(
                scholar_id=info["author_id"], defaults=defaults
            )
            Author.objects.get_or_create(profile=profile)
            profile_ids.append(profile.pk)

        if not authors_only and profile_ids:
            run, _ = queue_sync(requested_by=request.user, profile_ids=profile_ids)
            messages.success(
                request,
                f"Imported {len(profile_ids)} authors; refresh #{run.pk} queued.",
            )
        else:
            messages.success(request, f"Imported {len(profile_ids)} authors.")
        log_user_action(request.user, "Imported authors from CSV")
        return redirect("dashboard:authors")


class DownloadSampleBulkFileView(View):
    def get(self, request):
        sample_data = SampleAuthorData().get_author_sample_data()
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            'attachment; filename="bulk_author_upload_sample.csv"'
        )
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(
            ["scholar", "name", "email", "college", "school", "department", "rank"]
        )
        for data in sample_data:
            writer.writerow(
                [
                    data["scholar"],
                    data.get("name", ""),
                    data["email"],
                    data["college"],
                    data["school"],
                    data["department"],
                    data["rank"],
                ]
            )
        return response
