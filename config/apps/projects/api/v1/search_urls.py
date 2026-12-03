from django.urls import path

from . import views

app_name = "search"

# GET /api/v1/search/?q=...  (projects, tasks and comments at once)
urlpatterns = [
    path("", views.SearchView.as_view(), name="search"),
]
