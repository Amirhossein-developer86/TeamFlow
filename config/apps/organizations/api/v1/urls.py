from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "organizations"

# organizations/, organizations/current/, organizations/<id>/
router = SimpleRouter()
router.register("", views.OrganizationViewSet, basename="organization")

# The members live inside an organization (two ids in the URL), so their routes
# are written by hand: one ViewSet, with the HTTP method -> action table.
member_list = views.OrganizationMemberViewSet.as_view({"get": "list", "post": "create"})
member_detail = views.OrganizationMemberViewSet.as_view(
    {"get": "retrieve", "patch": "partial_update", "delete": "destroy"}
)

urlpatterns = router.urls + [
    path("<int:organization_id>/dashboard/", views.DashboardView.as_view(), name="dashboard"),
    path("<int:organization_id>/members/", member_list, name="member-list"),
    path("<int:organization_id>/members/<int:membership_id>/", member_detail, name="member-detail"),
]
