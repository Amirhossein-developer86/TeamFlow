from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "tasks"

# tasks/, tasks/<id>/, tasks/<id>/move/, tasks/<id>/subtasks/, labels/, labels/<id>/
router = SimpleRouter()
router.register("tasks", views.TaskViewSet, basename="task")
router.register("labels", views.LabelViewSet, basename="label")

# The attachments of a task are nested in the task (`task_id` in the URL), like its
# comments: written by hand, one ViewSet with the HTTP method -> action table.
# (The `id` converter is registered in apps/teams/api/v1/urls.py.)
attachment_list = views.AttachmentViewSet.as_view({"get": "list", "post": "create"})
attachment_detail = views.AttachmentViewSet.as_view({"get": "retrieve", "delete": "destroy"})
attachment_download = views.AttachmentViewSet.as_view({"get": "download"})

urlpatterns = router.urls + [
    path("tasks/<id:task_id>/attachments/", attachment_list, name="attachment-list"),
    path("attachments/<id:attachment_id>/", attachment_detail, name="attachment-detail"),
    path(
        "attachments/<id:attachment_id>/download/",
        attachment_download,
        name="attachment-download",
    ),
]
