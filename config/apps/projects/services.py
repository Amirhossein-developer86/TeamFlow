"""Write operations on the board that need more than one query (ordering)."""

from django.db import transaction
from django.db.models import Max

from .models import Column, Project

DEFAULT_COLUMNS = (("To Do", False), ("In Progress", False), ("Done", True))


def lock_project(project_id):
    """
    Row lock on the project: two people dragging cards of the same board at the
    same moment are handled one after the other. Call it inside `atomic()`.
    """
    return Project.objects.select_for_update().get(pk=project_id)


def create_default_columns(project):
    Column.objects.bulk_create(
        [
            Column(
                organization_id=project.organization_id,
                project=project,
                name=name,
                position=index,
                is_done=is_done,
            )
            for index, (name, is_done) in enumerate(DEFAULT_COLUMNS)
        ]
    )


def renumber(items):
    """Give `items` (model instances with a `position`) the positions 0, 1, 2, ... in one query."""
    changed = []
    for index, item in enumerate(items):
        if item.position != index:
            item.position = index
            changed.append(item)
    if changed:
        type(changed[0]).objects.bulk_update(changed, ["position"])


def next_column_position(project):
    last = Column.objects.filter(project=project).aggregate(last=Max("position"))["last"]
    return 0 if last is None else last + 1


@transaction.atomic
def move_column(column, position):
    """Put `column` at index `position` of the board (clamped) and renumber the others."""
    lock_project(column.project_id)
    siblings = list(
        Column.objects.filter(project_id=column.project_id)
        .exclude(pk=column.pk)
        .order_by("position", "id")
    )
    index = max(0, min(position, len(siblings)))
    siblings.insert(index, column)
    renumber(siblings)
    return column
