import re

from django.db.models import Case, IntegerField, Q, Value, When


MAX_QUERY_LENGTH = 200
MAX_SEARCH_TERMS = 8


PROFILE_SEARCH_FIELDS = (
    "name",
    "scholar_id",
    "source_author_id",
    "orcid",
    "email",
    "affiliation",
    "college",
    "school",
    "department",
    "rank",
    "data_source",
)

PUBLICATION_SEARCH_FIELDS = (
    "title",
    "authors",
    "journal",
    "doi",
    "external_id",
    "citation_id",
    "thematic_area",
    "source",
    "author_entities__profile__name",
    "author_entities__profile__scholar_id",
    "author_entities__profile__orcid",
    "author_entities__profile__college",
    "author_entities__profile__school",
    "author_entities__profile__department",
)


def normalize_query(value):
    """Return a bounded, whitespace-normalized user search query."""

    return " ".join((value or "").strip().split())[:MAX_QUERY_LENGTH]


def search_terms(query):
    """Split words while preserving phrases wrapped in double quotes."""

    terms = []
    for phrase, word in re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"|(\S+)', query):
        term = (phrase or word).strip().strip('"')
        if term:
            terms.append(term)
        if len(terms) == MAX_SEARCH_TERMS:
            break
    return terms


def build_search_filter(query, fields, include_year=False):
    """Require every search term to match at least one supplied field."""

    combined = Q()
    for term in search_terms(query):
        term_filter = Q()
        for field in fields:
            term_filter |= Q(**{f"{field}__icontains": term})
        if include_year and term.isdigit() and len(term) == 4:
            term_filter |= Q(year=int(term))
        combined &= term_filter
    return combined


def search_profiles(queryset, query):
    query = normalize_query(query)
    if not query:
        return queryset
    return queryset.filter(
        build_search_filter(query, PROFILE_SEARCH_FIELDS)
    ).distinct()


def search_publications(queryset, query):
    query = normalize_query(query)
    if not query:
        return queryset
    return queryset.filter(
        build_search_filter(
            query,
            PUBLICATION_SEARCH_FIELDS,
            include_year=True,
        )
    ).distinct()


def with_profile_relevance(queryset, query):
    query = normalize_query(query)
    return queryset.annotate(
        search_relevance=Case(
            When(name__iexact=query, then=Value(100)),
            When(scholar_id__iexact=query, then=Value(95)),
            When(orcid__iexact=query, then=Value(95)),
            When(email__iexact=query, then=Value(90)),
            When(name__istartswith=query, then=Value(80)),
            When(name__icontains=query, then=Value(60)),
            When(department__iexact=query, then=Value(50)),
            When(school__iexact=query, then=Value(45)),
            When(college__iexact=query, then=Value(40)),
            default=Value(10),
            output_field=IntegerField(),
        )
    )


def with_publication_relevance(queryset, query):
    query = normalize_query(query)
    return queryset.annotate(
        search_relevance=Case(
            When(title__iexact=query, then=Value(100)),
            When(doi__iexact=query, then=Value(95)),
            When(external_id__iexact=query, then=Value(90)),
            When(title__istartswith=query, then=Value(80)),
            When(title__icontains=query, then=Value(60)),
            When(journal__iexact=query, then=Value(50)),
            default=Value(10),
            output_field=IntegerField(),
        )
    )


def pagination_query(request):
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()
