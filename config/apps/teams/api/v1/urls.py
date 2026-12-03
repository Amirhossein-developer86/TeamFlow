from django.urls import path, register_converter
from rest_framework.routers import SimpleRouter

from . import views


class BoundedIdConverter:
    """Ids of up to 18 digits: bigger numbers cannot exist, so the URL simply does not match (404)."""

    regex = r"[0-9]{1,18}"

    def to_python(self, value):
        return int(value)

    def to_url(self, value):
        return str(value)


register_converter(BoundedIdConverter, "id")

app_name = "teams"

# teams/, teams/<id>/
router = SimpleRouter()
router.register("", views.TeamViewSet, basename="team")

# The members live inside a team (two ids in the URL), so their routes are
# written by hand: one ViewSet, with the HTTP method -> action table.
member_list = views.TeamMemberViewSet.as_view({"get": "list", "post": "create"})
member_detail = views.TeamMemberViewSet.as_view(
    {"get": "retrieve", "patch": "partial_update", "delete": "destroy"}
)

urlpatterns = router.urls + [
    path("<id:team_id>/members/", member_list, name="member-list"),
    path("<id:team_id>/members/<id:membership_id>/", member_detail, name="member-detail"),
]
