from django.db import IntegrityError, transaction
from rest_framework import serializers

from apps.organizations.api.v1.serializers import UserBriefSerializer
from apps.projects.models import Column, Project
from apps.projects.permissions import require
from apps.projects.search import MAX_QUERY_LENGTH, marked
from apps.projects.services import (
    create_default_columns,
    lock_project,
    move_column,
    next_column_position,
)
from apps.tasks.api.v1.serializers import TaskCardSerializer
from apps.teams.api.v1.views import visible_teams


class ProjectBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ("id", "name", "team", "status")
        read_only_fields = fields


class ProjectSerializer(serializers.ModelSerializer):
    team_name = serializers.CharField(source="team.name", read_only=True)
    columns_count = serializers.SerializerMethodField()
    tasks_count = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = (
            "id",
            "team",
            "team_name",
            "name",
            "description",
            "status",
            "start_date",
            "end_date",
            "columns_count",
            "tasks_count",
            "created_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_by", "created_at", "updated_at")
        validators = []  # uniqueness is checked (ignoring case) in validate()

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if getattr(request, "tenant", None) is not None:
            # A team the user cannot see is "Invalid pk", exactly like a team that does not exist.
            fields["team"].queryset = visible_teams(request)
        return fields

    def get_columns_count(self, obj):
        count = getattr(obj, "columns_count", None)
        return obj.columns.count() if count is None else count

    def get_tasks_count(self, obj):
        count = getattr(obj, "tasks_count", None)
        return obj.tasks.count() if count is None else count

    def validate_team(self, team):
        request = self.context["request"]
        if self.instance is None:
            require(request, team, "project.create", "You cannot create projects in this team.")
        elif team.pk != self.instance.team_id:
            raise serializers.ValidationError("A project cannot be moved to another team.")
        return team

    def validate(self, attrs):
        instance = self.instance
        team = attrs.get("team") or (instance.team if instance else None)
        name = attrs.get("name", instance.name if instance else None)
        if team is not None and name is not None:
            duplicates = Project.objects.filter(team=team, name__iexact=name)
            if instance is not None:
                duplicates = duplicates.exclude(pk=instance.pk)
            if duplicates.exists():
                raise serializers.ValidationError(
                    {"name": "A project with this name already exists in the team."}
                )
        start = attrs.get("start_date", instance.start_date if instance else None)
        end = attrs.get("end_date", instance.end_date if instance else None)
        if start and end and end < start:
            raise serializers.ValidationError({"end_date": "End date cannot be before the start date."})
        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        try:
            with transaction.atomic():
                project = Project.objects.create(
                    organization=request.tenant, created_by=request.user, **validated_data
                )
                create_default_columns(project)
        except IntegrityError:
            raise serializers.ValidationError(
                {"name": "A project with this name already exists in the team."}
            )
        return project


class ColumnSerializer(serializers.ModelSerializer):
    """Context: request and project (the project of the URL)."""

    position = serializers.IntegerField(min_value=0, max_value=100000, required=False)
    tasks_count = serializers.SerializerMethodField()

    class Meta:
        model = Column
        fields = ("id", "name", "position", "is_done", "tasks_count", "created_at")
        read_only_fields = ("id", "created_at")

    def get_tasks_count(self, obj):
        count = getattr(obj, "tasks_count", None)
        return obj.tasks.count() if count is None else count

    def validate_name(self, value):
        project = self.context["project"]
        duplicates = Column.objects.filter(project=project, name__iexact=value)
        if self.instance is not None:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError("A column with this name already exists in the project.")
        return value

    def create(self, validated_data):
        project = self.context["project"]
        position = validated_data.pop("position", None)
        try:
            with transaction.atomic():
                lock_project(project.pk)
                column = Column.objects.create(
                    organization_id=project.organization_id,
                    project=project,
                    position=next_column_position(project),
                    **validated_data,
                )
                if position is not None:
                    move_column(column, position)
        except IntegrityError:
            raise serializers.ValidationError({"name": "A column with this name already exists."})
        return column

    def update(self, instance, validated_data):
        position = validated_data.pop("position", None)
        try:
            with transaction.atomic():
                for attr, value in validated_data.items():
                    setattr(instance, attr, value)
                instance.save()
                if position is not None:
                    move_column(instance, position)
        except IntegrityError:
            raise serializers.ValidationError({"name": "A column with this name already exists."})
        return instance


class MoveColumnSerializer(serializers.Serializer):
    position = serializers.IntegerField(min_value=0, max_value=100000)


class BoardColumnSerializer(ColumnSerializer):
    """A column with its (top-level) task cards, prefetched by the board view as `board_tasks`."""

    tasks = TaskCardSerializer(source="board_tasks", many=True, read_only=True)

    class Meta(ColumnSerializer.Meta):
        fields = ColumnSerializer.Meta.fields + ("tasks",)


# ---------------------------------------------------------------------------
# Global search: GET /search/?q=...  (see `SearchView`)
# ---------------------------------------------------------------------------

SEARCH_TYPES = ("projects", "tasks", "comments")
SEARCH_DEFAULT_LIMIT = 10
SEARCH_MAX_LIMIT = 50


class SearchParamsSerializer(serializers.Serializer):
    """
    ?q=text            required, 2 to 200 characters
    &type=tasks,comments   optional: any of projects, tasks, comments (default: all)
    &limit=10&offset=0     per type (limit 1..50)
    """

    q = serializers.CharField(min_length=2, max_length=MAX_QUERY_LENGTH)
    type = serializers.CharField(required=False)
    limit = serializers.IntegerField(min_value=1, max_value=SEARCH_MAX_LIMIT, default=SEARCH_DEFAULT_LIMIT)
    offset = serializers.IntegerField(min_value=0, max_value=100000, default=0)

    def validate_type(self, value):
        types = []
        for name in (part.strip().lower() for part in value.split(",")):
            if not name:
                continue
            if name not in SEARCH_TYPES:
                raise serializers.ValidationError(
                    f"Unknown type '{name}'. Use: {', '.join(SEARCH_TYPES)}."
                )
            if name not in types:
                types.append(name)
        if not types:
            raise serializers.ValidationError(f"Use: {', '.join(SEARCH_TYPES)}.")
        return types


class SearchResultSerializer(serializers.Serializer):
    """
    What every hit has: `rank` (bigger = better match) and headlines: the text with
    the matched words between the markers of `apps.projects.search` (plain text,
    NOT html: escape it first, then replace the markers).
    """

    id = serializers.IntegerField(read_only=True)
    rank = serializers.FloatField(source="search_rank", read_only=True)


class ProjectSearchSerializer(SearchResultSerializer):
    name = serializers.CharField(read_only=True)
    name_headline = serializers.CharField(read_only=True)
    description_headline = serializers.SerializerMethodField()
    status = serializers.CharField(read_only=True)
    team = serializers.IntegerField(source="team_id", read_only=True)
    team_name = serializers.CharField(source="team.name", read_only=True)

    def get_description_headline(self, obj):
        return marked(obj.description_headline)


class TaskSearchSerializer(SearchResultSerializer):
    title = serializers.CharField(read_only=True)
    title_headline = serializers.CharField(read_only=True)
    description_headline = serializers.SerializerMethodField()
    priority = serializers.IntegerField(read_only=True)
    project = serializers.IntegerField(source="project_id", read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    column = serializers.IntegerField(source="column_id", read_only=True)
    column_name = serializers.CharField(source="column.name", read_only=True)
    parent = serializers.IntegerField(source="parent_id", read_only=True, allow_null=True)
    assignee = UserBriefSerializer(read_only=True, allow_null=True)

    def get_description_headline(self, obj):
        return marked(obj.description_headline)


class CommentSearchSerializer(SearchResultSerializer):
    body_headline = serializers.CharField(read_only=True)
    task = serializers.IntegerField(source="task_id", read_only=True)
    task_title = serializers.CharField(source="task.title", read_only=True)
    project = serializers.IntegerField(source="task.project_id", read_only=True)
    project_name = serializers.CharField(source="task.project.name", read_only=True)
    author = UserBriefSerializer(read_only=True, allow_null=True)
    created_at = serializers.DateTimeField(read_only=True)
