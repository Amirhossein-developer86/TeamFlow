"""Write operations on tasks that need more than one query (ordering)."""

from django.db import transaction
from django.db.models import Max

from apps.projects.services import lock_project, renumber

from .models import Task


def next_task_position(column, parent_id=None):
    """The position at the end of the group (column, parent)."""
    last = Task.objects.filter(column=column, parent_id=parent_id).aggregate(last=Max("position"))["last"]
    return 0 if last is None else last + 1


@transaction.atomic
def move_task(task, column, position=None):
    """
    Move `task` into `column` at index `position` (None = the end; too big =
    the end) and renumber the group it left and the group it entered, so that
    positions stay 0, 1, 2, ... (this is what drag & drop sends).
    """
    lock_project(task.project_id)
    old_column_id = task.column_id

    siblings = list(
        Task.objects.filter(column=column, parent_id=task.parent_id)
        .exclude(pk=task.pk)
        .order_by("position", "id")
    )
    index = len(siblings) if position is None else max(0, min(position, len(siblings)))
    siblings.insert(index, task)

    task.column = column
    task.sync_completed_at()
    renumber(siblings)  # also sets task.position
    task.save(update_fields=["column", "completed_at", "position", "updated_at"])

    if old_column_id != column.pk:
        left_behind = list(
            Task.objects.filter(column_id=old_column_id, parent_id=task.parent_id)
            .exclude(pk=task.pk)
            .order_by("position", "id")
        )
        renumber(left_behind)
    return task
