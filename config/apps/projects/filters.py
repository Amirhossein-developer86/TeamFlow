"""
What the user may see (`visible_projects`) and what every list endpoint shares:
the building blocks of the DRF query-string features (filtering with
django-filter, `?q=` search, `?ordering=` and the optional `?limit=&offset=`
pagination), so that a ViewSet only declares *which* fields it supports.

`?q=` is a PostgreSQL full-text search for the views that declare `fts_vector`
(projects, tasks, comments; see `apps/projects/search.py`) and the simple
"contains" search of DRF (`search_fields`) for the others (teams, labels).
"""

import django_filters
from django import forms
from django.db.models import F
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import LimitOffsetPagination

from .models import Project
from .search import MAX_QUERY_LENGTH, rank, search_query

MAX_ID = 2**63 - 1  # bigger numbers cannot be an id (and would be a database error)


# ---------------------------------------------------------------------------
# Filters (django-filter): used by the `filterset_class` of the ViewSets.
# Every value is validated; a wrong one is a 400 with the name of the parameter.
# ---------------------------------------------------------------------------


class IdFilter(django_filters.Filter):
    """`?project=12`: a positive integer that can be an id."""

    field_class = forms.IntegerField

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("min_value", 0)
        kwargs.setdefault("max_value", MAX_ID)
        super().__init__(*args, **kwargs)


class TrueFalseFilter(django_filters.ChoiceFilter):
    """`?completed=true|false` (anything else is a 400); the filtering is done by `method`."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("choices", [("true", "true"), ("false", "false")])
        super().__init__(*args, **kwargs)


def date_filter(field_name, lookup_expr):
    """`?end_date_before=2026-12-31` (this format only)."""
    return django_filters.DateFilter(
        field_name=field_name, lookup_expr=lookup_expr, input_formats=["%Y-%m-%d"]
    )


class ProjectFilter(django_filters.FilterSet):
    """?team=<id>&status=active|archived"""

    team = IdFilter(field_name="team_id")
    status = django_filters.ChoiceFilter(choices=Project.Status.choices)

    class Meta:
        model = Project
        fields = []


# ---------------------------------------------------------------------------
# Ordering and pagination
# ---------------------------------------------------------------------------


def apply_ordering(queryset, request, allowed, default):
    """
    `?ordering=name,-created_at`. `allowed` maps the public name to the model
    field; an unknown name is a 400. The id is added so the order is stable.
    """
    raw = request.query_params.get("ordering")
    if not raw:
        return queryset.order_by(*default)
    order = []
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        name = part.lstrip("-")
        if name not in allowed:
            raise ValidationError({"ordering": [f"Unknown ordering field '{name}'."]})
        field = F(allowed[name])
        # Empty values (e.g. no end date) always come last, in both directions: PostgreSQL
        # and sqlite disagree about where NULL goes unless it is said explicitly.
        order.append(field.desc(nulls_last=True) if part.startswith("-") else field.asc(nulls_last=True))
    return queryset.order_by(*order, "id")


class ApiOrderingFilter(OrderingFilter):
    """
    `?ordering=name,-created_at`, limited to the `ordering_fields` of the view
    (a list of names); `ordering` of the view is the default order. Unlike the
    stock filter, an unknown field is a 400 and empty values come last.
    """

    def filter_queryset(self, request, queryset, view):
        fields = getattr(view, "ordering_fields", None) or []
        default = tuple(getattr(view, "ordering", None) or ())
        if "search_rank" in queryset.query.annotations and not request.query_params.get("ordering"):
            # A full-text search (`FullTextSearchFilter`): the best match first, the
            # default order of the view only decides between equal matches.
            return queryset.order_by("-search_rank", *default, "id")
        if not default and not request.query_params.get("ordering"):
            return queryset  # keep the order of the queryset
        return apply_ordering(queryset, request, {name: name for name in fields}, default)


class FullTextSearchFilter(SearchFilter):
    """
    `?q=text`: PostgreSQL full-text search for a view that declares

        fts_vector = staticmethod(task_vector)   # a function of apps/projects/search.py

    Every word of the text must match the beginning of a word of the row
    (`?q=log bu` finds "Fix login bug"), the rows are annotated with `search_rank` and,
    unless `?ordering=` is given, the best match comes first (see `ApiOrderingFilter`).
    The index of the model is used because the query repeats the expression of the index.

    A view without `fts_vector` keeps the stock behaviour of DRF (`search_fields`, "contains").
    """

    def filter_queryset(self, request, queryset, view):
        vector_factory = getattr(view, "fts_vector", None)
        if vector_factory is None:
            return super().filter_queryset(request, queryset, view)

        text = request.query_params.get(self.search_param, "")
        if not text.strip():
            return queryset
        if len(text) > MAX_QUERY_LENGTH:
            raise ValidationError(
                {self.search_param: [f"Use at most {MAX_QUERY_LENGTH} characters."]}
            )
        query = search_query(text)
        if query is None:  # only punctuation: there is no word to look for
            return queryset.none()
        return (
            queryset.alias(fts=vector_factory())  # alias: the vector is not selected, only matched
            .filter(fts=query)
            .annotate(search_rank=rank(vector_factory(), query))
        )


class OptionalLimitOffsetPagination(LimitOffsetPagination):
    """
    `?limit=20&offset=40` answers `{"count", "next", "previous", "results"}`
    (at most 100 per page). Without `?limit=` the list is returned as it is, a
    plain JSON array.
    """

    default_limit = None
    max_limit = 100


class ListQueryMixin:
    """
    The query-string features of a list endpoint, for a ViewSet:

    * `filterset_class`: filters, `fts_vector` (full-text) or `search_fields`
      ("contains"): `?q=text`,
    * `ordering_fields` / `ordering`: `?ordering=-created_at`,
    * `?limit=` / `?offset=`: pagination.

    They only apply to the `list` action (not to the lookup of one object).
    """

    pagination_class = OptionalLimitOffsetPagination
    filter_backends = [DjangoFilterBackend, FullTextSearchFilter, ApiOrderingFilter]

    def filter_queryset(self, queryset):
        if getattr(self, "action", None) != "list":
            return queryset
        return super().filter_queryset(queryset)


# ---------------------------------------------------------------------------
# What the user may see
# ---------------------------------------------------------------------------


def visible_projects(request):
    """
    Projects of the teams the user may know about (see `visible_teams`): all
    teams for organization owners/admins, only their own teams for everybody
    else. A hidden project is a 404, never a 403. Always inside the current tenant.
    """
    # Imported here: the teams views use `ListQueryMixin` from this module.
    from apps.teams.api.v1.views import visible_teams

    return (
        Project.objects.for_organization(request.tenant)
        .filter(team__in=visible_teams(request))
        .select_related("team")
    )
