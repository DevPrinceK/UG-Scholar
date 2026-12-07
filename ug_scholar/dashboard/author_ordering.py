from django.db.models import Count, IntegerField, Sum, Value
from django.db.models.functions import Coalesce


# Match the counts displayed in the author tables. The final keys keep ties
# deterministic across pages when all three research metrics are equal.
AUTHOR_RANKING = ("-citation_count", "-publication_count", "-h_index", "name", "pk")


def with_author_counts(queryset):
    return queryset.annotate(
        publication_count=Count("author__publications", distinct=True),
        citation_count=Coalesce(
            Sum("author__publications__citations"),
            Value(0),
            output_field=IntegerField(),
        ),
    )
