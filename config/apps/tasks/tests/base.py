import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.organizations.tests.base import Role as OrgRole
from apps.projects.tests.base import (
    ProjectAPITestCase,
    TeamRole,
)  # noqa: F401  (re-exported)
from apps.tasks.models import Attachment, Label, Task


class TaskAPITestCase(ProjectAPITestCase):
    """
    The projects company plus a project "Website" (columns To Do / In Progress /
    Done) and helpers for tasks and labels.
    """

    def setUp(self):
        super().setUp()
        self.project = self.make_project(name="Website")
        self.todo = self.col(self.project, "To Do")
        self.doing = self.col(self.project, "In Progress")
        self.done = self.col(self.project, "Done")

    def make_task(self, title="Task", project=None, column=None, **extra):
        project = project or self.project
        column = column or self.col(project, "To Do")
        return Task.objects.create(
            organization=project.organization,
            project=project,
            column=column,
            title=title,
            **extra
        )

    def make_label(self, name="bug", project=None, color="#ff0000"):
        project = project or self.project
        return Label.objects.create(
            organization=project.organization, project=project, name=name, color=color
        )

    def titles(self, column):
        """Titles of the top-level tasks of a column, in board order."""
        return list(
            Task.objects.filter(column=column, parent__isnull=True).values_list(
                "title", flat=True
            )
        )

    # URL helpers
    @staticmethod
    def tasks_url():
        return reverse("tasks:task-list")

    @staticmethod
    def task_url(task_id):
        return reverse("tasks:task-detail", args=[task_id])

    @staticmethod
    def move_url(task_id):
        return reverse("tasks:task-move", args=[task_id])

    @staticmethod
    def subtasks_url(task_id):
        return reverse("tasks:task-subtasks", args=[task_id])

    @staticmethod
    def labels_url():
        return reverse("tasks:label-list")

    @staticmethod
    def label_url(label_id):
        return reverse("tasks:label-detail", args=[label_id])


def image_bytes(fmt="PNG", size=(40, 30), color=(200, 30, 30)):
    """The bytes of a real (tiny) image."""
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, fmt)
    return buffer.getvalue()


PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class AttachmentAPITestCase(TaskAPITestCase):
    """The tasks company plus a task \"Fix login\" and helpers for attachments."""

    def setUp(self):
        super().setUp()
        self.task = self.make_task("Fix login")

    def upload(
        self, user, name="photo.png", content=None, task=None, organization=None
    ):
        """POST a file as `user` (multipart); the on_commit callbacks (Celery, eager) are run."""
        task = task or self.task
        content = image_bytes() if content is None else content
        self.act_as(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                self.attachments_url(task.pk),
                {"file": SimpleUploadedFile(name, content)},
                format="multipart",
                HTTP_X_ORGANIZATION=str((organization or self.org).pk),
            )

    def make_attachment(self, name="photo.png", task=None, user=None, content=None):
        """An attachment created by the API (so the file really is in the storage)."""
        user = user or self.t_member
        task = task or self.task
        response = self.upload(
            user, name, content, task, organization=task.organization
        )
        assert response.status_code == 201, response.content
        return Attachment.objects.get(pk=response.data["id"])

    def make_other_company(self):
        """A second organization with its own team, project, task and attachment."""
        self.org_b = self.make_org("Beta")
        self.b_owner = self.make_user("owner@beta.com")
        self.add_member(self.org_b, self.b_owner, OrgRole.OWNER)
        self.team_b = self.make_team(self.org_b, "Backend", owner=self.b_owner)
        self.project_b = self.make_project(self.team_b, "Beta site")
        self.task_b = self.make_task("Beta task", project=self.project_b)
        self.attachment_b = self.make_attachment(
            "secret.png", task=self.task_b, user=self.b_owner
        )

    # URL helpers
    @staticmethod
    def attachments_url(task_id):
        return reverse("tasks:attachment-list", args=[task_id])

    @staticmethod
    def attachment_url(attachment_id):
        return reverse("tasks:attachment-detail", args=[attachment_id])

    @staticmethod
    def download_url(attachment_id):
        return reverse("tasks:attachment-download", args=[attachment_id])
