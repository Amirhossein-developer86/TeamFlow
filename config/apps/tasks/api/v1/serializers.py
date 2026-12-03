from functools import partial

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from rest_framework import serializers

from apps.organizations.api.v1.serializers import UserBriefSerializer
from apps.projects.models import Column, Project
from apps.projects.permissions import require
from apps.projects.filters import visible_projects
from apps.projects.services import lock_project
from apps.tasks.models import Attachment, Label, Task
from apps.tasks.services import move_task, next_task_position
from apps.tasks.tasks import enqueue_attachment_processing
from apps.tasks.validators import validate_attachment
from apps.teams.models import TeamMembership

User = get_user_model()

# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


class LabelBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Label
        fields = ("id", "name", "color")
        read_only_fields = fields


class LabelSerializer(serializers.ModelSerializer):
    project = serializers.PrimaryKeyRelatedField(queryset=Project.objects.none())

    class Meta:
        model = Label
        fields = ("id", "project", "name", "color", "created_at")
        read_only_fields = ("id", "created_at")
        validators = []  # uniqueness is checked (ignoring case) in validate()

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if getattr(request, "tenant", None) is not None:
            fields["project"].queryset = visible_projects(request)
        return fields

    def validate_project(self, project):
        request = self.context["request"]
        if self.instance is None:
            require(request, project.team, "label.manage", "You cannot create labels in this project.")
        elif project.pk != self.instance.project_id:
            raise serializers.ValidationError("A label cannot be moved to another project.")
        return project

    def validate(self, attrs):
        instance = self.instance
        project = attrs.get("project") or (instance.project if instance else None)
        name = attrs.get("name", instance.name if instance else None)
        if project is not None and name is not None:
            duplicates = Label.objects.filter(project=project, name__iexact=name)
            if instance is not None:
                duplicates = duplicates.exclude(pk=instance.pk)
            if duplicates.exists():
                raise serializers.ValidationError(
                    {"name": "A label with this name already exists in the project."}
                )
        return attrs

    def create(self, validated_data):
        try:
            with transaction.atomic():
                return Label.objects.create(
                    organization=self.context["request"].tenant, **validated_data
                )
        except IntegrityError:
            raise serializers.ValidationError(
                {"name": "A label with this name already exists in the project."}
            )


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


class TaskCardSerializer(serializers.ModelSerializer):
    """The light version of a task: cards of the board and the subtasks of a task."""

    assignee_detail = UserBriefSerializer(source="assignee", read_only=True)
    labels_detail = LabelBriefSerializer(source="labels", many=True, read_only=True)
    subtasks_count = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = (
            "id",
            "title",
            "column",
            "parent",
            "priority",
            "position",
            "assignee",
            "assignee_detail",
            "labels_detail",
            "start_date",
            "end_date",
            "completed_at",
            "subtasks_count",
        )
        read_only_fields = fields

    def get_subtasks_count(self, obj):
        count = getattr(obj, "subtasks_count", None)
        return obj.subtasks.count() if count is None else count


class TaskSerializer(serializers.ModelSerializer):
    """
    Create / update / list. Context: request, and `parent` when a subtask is created.

    * `project` is only needed when a task is created (and cannot change later),
    * `column` is the status: omitted on create = the first column of the project;
      on update it moves the task to the end of that column (use /move/ to choose the place),
    * `position`, `completed_at`, `parent`, `created_by` are never taken from the body.
    """

    project = serializers.PrimaryKeyRelatedField(queryset=Project.objects.none(), required=False)
    column = serializers.PrimaryKeyRelatedField(queryset=Column.objects.none(), required=False)
    assignee = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.none(), required=False, allow_null=True
    )
    labels = serializers.PrimaryKeyRelatedField(
        queryset=Label.objects.none(), many=True, required=False
    )
    assignee_detail = UserBriefSerializer(source="assignee", read_only=True)
    labels_detail = LabelBriefSerializer(source="labels", many=True, read_only=True)
    subtasks_count = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = (
            "id",
            "project",
            "parent",
            "column",
            "title",
            "description",
            "priority",
            "position",
            "assignee",
            "assignee_detail",
            "labels",
            "labels_detail",
            "start_date",
            "end_date",
            "completed_at",
            "subtasks_count",
            "created_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "parent",
            "position",
            "completed_at",
            "created_by",
            "created_at",
            "updated_at",
        )

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None)
        if tenant is not None:
            # Every related object is looked up inside the tenant only.
            fields["project"].queryset = visible_projects(request)
            fields["column"].queryset = Column.objects.for_organization(tenant)
            fields["assignee"].queryset = User.objects.filter(memberships__organization=tenant)
            fields["labels"].child_relation.queryset = Label.objects.for_organization(tenant)
        return fields

    def get_subtasks_count(self, obj):
        count = getattr(obj, "subtasks_count", None)
        return obj.subtasks.count() if count is None else count

    # -- validation ---------------------------------------------------------

    def validate(self, attrs):
        request = self.context["request"]
        instance = self.instance
        parent = self.context.get("parent")

        if instance is None:
            if parent is not None:
                if parent.parent_id is not None:
                    raise serializers.ValidationError({"parent": "A subtask cannot have subtasks."})
                project = parent.project
                attrs["parent"] = parent
            else:
                project = attrs.get("project")
                if project is None:
                    raise serializers.ValidationError({"project": ["This field is required."]})
            attrs["project"] = project
            require(request, project.team, "task.create", "You cannot create tasks in this project.")
        else:
            project = instance.project
            if "project" in attrs and attrs.pop("project").pk != instance.project_id:
                raise serializers.ValidationError({"project": "A task cannot be moved to another project."})

        column = attrs.get("column")
        if column is not None and column.project_id != project.pk:
            raise serializers.ValidationError({"column": "This column does not belong to the project."})
        if instance is None and column is None:
            column = project.columns.order_by("position", "id").first()
            if column is None:
                raise serializers.ValidationError({"column": "The project has no columns yet."})
            attrs["column"] = column

        assignee = attrs.get("assignee")
        if assignee is not None and not (
            TeamMembership.objects.filter(team_id=project.team_id, user=assignee)
            .exclude(role=TeamMembership.Role.VIEWER)
            .exists()
        ):
            raise serializers.ValidationError(
                {"assignee": "The assignee must be a member of the project's team (not a viewer)."}
            )

        for label in attrs.get("labels", ()):
            if label.project_id != project.pk:
                raise serializers.ValidationError({"labels": "A label belongs to another project."})

        start = attrs.get("start_date", instance.start_date if instance else None)
        end = attrs.get("end_date", instance.end_date if instance else None)
        if start and end and end < start:
            raise serializers.ValidationError({"end_date": "End date cannot be before the start date."})
        return attrs

    # -- writing ------------------------------------------------------------

    def create(self, validated_data):
        request = self.context["request"]
        labels = validated_data.pop("labels", [])
        column = validated_data["column"]
        with transaction.atomic():
            lock_project(validated_data["project"].pk)
            task = Task(
                organization=request.tenant,
                created_by=request.user,
                position=next_task_position(column, validated_data.get("parent")),
                **validated_data,
            )
            task.sync_completed_at()
            task.save()
            task.labels.set(labels)
        return task

    def update(self, instance, validated_data):
        labels = validated_data.pop("labels", None)
        column = validated_data.pop("column", None)
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()
            if labels is not None:
                instance.labels.set(labels)
            if column is not None and column.pk != instance.column_id:
                move_task(instance, column)
        return instance


class TaskDetailSerializer(TaskSerializer):
    """A task with its subtasks (retrieve, create, update, move)."""

    subtasks = TaskCardSerializer(many=True, read_only=True)

    class Meta(TaskSerializer.Meta):
        fields = TaskSerializer.Meta.fields + ("subtasks",)


class MoveTaskSerializer(serializers.Serializer):
    """What drag & drop sends: the column the card was dropped in and its index there."""

    column = serializers.PrimaryKeyRelatedField(queryset=Column.objects.none())
    position = serializers.IntegerField(min_value=0, max_value=100000, required=False)

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if getattr(request, "tenant", None) is not None:
            fields["column"].queryset = Column.objects.for_organization(request.tenant)
        return fields

    def validate_column(self, column):
        if column.project_id != self.context["task"].project_id:
            raise serializers.ValidationError("This column does not belong to the project of the task.")
        return column


# ---------------------------------------------------------------------------
# Attachments (section 9)
# ---------------------------------------------------------------------------


class AttachmentSerializer(serializers.ModelSerializer):
    """
    Upload: `multipart/form-data` with the field `file` (context: request and `task`).
    The answer is sent at once with `status: "pending"`; the checksum, the size of an
    image and its thumbnail are filled by a Celery task (`status` becomes "ready").
    The bytes are never public: `download_url` is an API endpoint that checks the
    permissions (`thumbnail_url`: the same endpoint with `?thumbnail=1`).
    """

    file = serializers.FileField(write_only=True, max_length=255)
    name = serializers.CharField(source="original_name", read_only=True)
    uploaded_by = UserBriefSerializer(read_only=True)
    download_url = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()

    class Meta:
        model = Attachment
        fields = (
            "id",
            "task",
            "file",
            "name",
            "content_type",
            "size",
            "kind",
            "status",
            "checksum",
            "width",
            "height",
            "uploaded_by",
            "download_url",
            "thumbnail_url",
            "created_at",
        )
        read_only_fields = tuple(f for f in fields if f != "file")

    def _download_url(self, obj):
        path = reverse("tasks:attachment-download", kwargs={"attachment_id": obj.pk})
        request = self.context.get("request")
        return request.build_absolute_uri(path) if request is not None else path

    def get_download_url(self, obj):
        return self._download_url(obj)

    def get_thumbnail_url(self, obj):
        return f"{self._download_url(obj)}?thumbnail=1" if obj.thumbnail else None

    def validate(self, attrs):
        task = self.context["task"]
        upload = attrs["file"]
        try:
            info = validate_attachment(upload)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"file": exc.messages})

        if task.attachments.count() >= settings.ATTACHMENT_MAX_PER_TASK:
            raise serializers.ValidationError(
                {"file": f"A task can have at most {settings.ATTACHMENT_MAX_PER_TASK} attachments."}
            )
        upload.name = info.name  # the cleaned name (the stored path only keeps its extension)
        attrs["info"] = info
        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        upload, info = validated_data["file"], validated_data["info"]
        with transaction.atomic():
            attachment = Attachment.objects.create(
                organization=request.tenant,
                task=self.context["task"],
                uploaded_by=request.user,
                file=upload,
                original_name=info.name,
                content_type=info.content_type,
                kind=info.kind,
                size=upload.size,
            )
            # After the commit: the worker must be able to find the row.
            transaction.on_commit(partial(enqueue_attachment_processing, attachment.pk))
        return attachment
