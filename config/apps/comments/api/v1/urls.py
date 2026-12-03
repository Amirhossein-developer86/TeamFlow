from django.urls import path

from . import views

app_name = "comments"

# The comments of a task are nested in the task (`task_id` in the URL), so the
# routes are written by hand: one ViewSet, with the HTTP method -> action table.
comment_list = views.CommentViewSet.as_view({"get": "list", "post": "create"})
comment_detail = views.CommentViewSet.as_view(
    {"get": "retrieve", "patch": "partial_update", "delete": "destroy"}
)

urlpatterns = [
    path("tasks/<id:task_id>/comments/", comment_list, name="comment-list"),
    path("comments/<id:comment_id>/", comment_detail, name="comment-detail"),
]
