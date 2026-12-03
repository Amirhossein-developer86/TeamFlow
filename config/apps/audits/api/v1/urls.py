from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "audits"

router = SimpleRouter()
router.register("audit-logs", views.AuditLogViewSet, basename="audit-log")

urlpatterns = [
    path(
        "tasks/<id:task_id>/activity/",
        views.TaskActivityViewSet.as_view({"get": "list"}),
        name="task-activity",
    ),
] + router.urls
