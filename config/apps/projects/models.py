from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import F, Q

from apps.organizations.models import TenantModel

from .search import project_vector

# ---------------------------------------------------------------------------
# Project  ->  Column (Kanban)  ->  Task (apps.tasks)
#
# Every model inherits from `TenantModel`, so each row carries its own
# `organization` and `Model.objects.for_organization(org)` is always available.
# The organization of a project is always the organization of its team; the
# serializers never take it from the request body.
# ---------------------------------------------------------------------------


class Project(TenantModel):
    """A project of one team."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived"

    team = models.ForeignKey("teams.Team", on_delete=models.CASCADE, related_name="projects")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_projects",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["team", "name"], name="unique_project_name_per_team"),
            models.CheckConstraint(
                condition=Q(start_date__isnull=True)
                | Q(end_date__isnull=True)
                | Q(end_date__gte=F("start_date")),
                name="project_end_date_not_before_start",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "team"], name="project_org_team_idx"),
            models.Index(fields=["organization", "status"], name="project_org_status_idx"),
            # full-text search (name weighs more than description), see apps/projects/search.py
            GinIndex(project_vector(), name="project_fts_gin_idx"),
        ]

    def __str__(self):
        return self.name


class Column(TenantModel):
    """
    A Kanban column of a project ("To Do", "In Progress", ...). The column a task
    sits in *is* its status. `position` is the order of the column in the board.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="columns")
    name = models.CharField(max_length=60)
    position = models.PositiveIntegerField(default=0)
    # Tasks that enter a "done" column get `completed_at`; the dashboard counts them as finished.
    is_done = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="unique_column_name_per_project"),
        ]
        indexes = [
            models.Index(fields=["project", "position"], name="column_project_position_idx"),
        ]

    def __str__(self):
        return f"{self.project}: {self.name}"
