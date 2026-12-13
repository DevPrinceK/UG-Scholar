from django.db.models import F

from api.publication_years import parse_publication_year


YEAR_NEWEST = F("year").desc(nulls_last=True)
YEAR_OLDEST = F("year").asc(nulls_last=True)


def filter_publication_year(queryset, value):
    value = (value or "").strip()
    if value == "unknown":
        return queryset.filter(year__isnull=True), value
    year = parse_publication_year(value)
    if year is None:
        return queryset, ""
    return queryset.filter(year=year), str(year)
