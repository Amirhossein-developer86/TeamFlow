from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "projects"

# projects/, projects/<id>/, projects/<id>/board/
router = SimpleRouter()
router.register("", views.ProjectViewSet, basename="project")

# The columns live inside a project (two ids in the URL), so their routes are
# written by hand: the same ViewSet, with the HTTP method -> action table.
column_list = views.ColumnViewSet.as_view({"get": "list", "post": "create"})
column_detail = views.ColumnViewSet.as_view(
    {"get": "retrieve", "patch": "partial_update", "delete": "destroy"}
)
column_move = views.ColumnViewSet.as_view({"post": "move"})

urlpatterns = router.urls + [
    path("<id:project_id>/columns/", column_list, name="column-list"),
    path("<id:project_id>/columns/<id:column_id>/", column_detail, name="column-detail"),
    path("<id:project_id>/columns/<id:column_id>/move/", column_move, name="column-move"),
]
