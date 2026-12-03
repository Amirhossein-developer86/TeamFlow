"""
The audit log is written here and nowhere else.

* `post_save` / `post_delete` record created / updated / deleted for every model
  in `AUDITED_MODELS` (updates store `{"field": [old, new]}`),
* `m2m_changed` records the labels added to / removed from a task.

The signals have no request, so *who* made the change comes from a context
variable: `ProjectPolicyPermission` calls `set_actor(request.user)` for every
request and the variable is cleared when the request is finished. Changes made
outside a request (shell, Celery, tests) have no actor ("system").
"""

import contextvars
import json
import logging

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.serializers.json import DjangoJSONEncoder
from django.core.signals import request_finished
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save

from .models import AuditLog

logger = logging.getLogger("audit")

# Models whose changes are recorded (add a model here to audit it).
AUDITED_MODELS = (
    "projects.Project",
    "projects.Column",
    "tasks.Task",
    "tasks.Label",
    "comments.Comment",
    "tasks.Attachment",
)

# Fields that change all the time and say nothing to a reader of the history.
# (`file` and `thumbnail` are stored files, not JSON values; the name, size and kind are logged.)
IGNORED_FIELDS = {"created_at", "updated_at", "position", "file", "thumbnail"}

_current_actor = contextvars.ContextVar("audit_actor", default=None)


def set_actor(user):
    """Remember who makes the changes of the current request."""
    _current_actor.set(user if getattr(user, "is_authenticated", False) else None)


def get_actor():
    return _current_actor.get()


def _clear_actor(**kwargs):
    _current_actor.set(None)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _jsonable(value):
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def _snapshot(instance):
    """The tracked fields of an object as `{field name: JSON value}` (foreign keys as ids)."""
    return {
        field.name: _jsonable(getattr(instance, field.attname))
        for field in instance._meta.concrete_fields
        if field.name not in IGNORED_FIELDS and not field.primary_key
    }


def _related_task_id(instance):
    label = instance._meta.label
    if label == "tasks.Task":
        return instance.pk
    if label in ("comments.Comment", "tasks.Attachment"):
        return instance.task_id
    return None


def _write(instance, action, changes):
    actor = get_actor()
    entry = AuditLog.objects.create(
        organization_id=instance.organization_id,
        actor_id=actor.pk if actor is not None else None,
        action=action,
        content_type=ContentType.objects.get_for_model(instance),
        object_id=instance.pk,
        object_repr=str(instance)[:255],
        changes=changes,
        related_task_id=_related_task_id(instance),
    )
    logger.info(
        "%s %s #%s (%s) by %s",
        action,
        instance._meta.label,
        instance.pk,
        entry.object_repr,
        actor.email if actor is not None else "system",
    )
    return entry


# ---------------------------------------------------------------------------
# receivers
# ---------------------------------------------------------------------------


def remember_old_values(sender, instance, raw=False, **kwargs):
    """Before an update: keep the stored values to compare with after saving."""
    instance._audit_old = None
    if raw or instance.pk is None:
        return
    old = sender._base_manager.filter(pk=instance.pk).first()
    if old is not None:
        instance._audit_old = _snapshot(old)


def log_save(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    if created:
        _write(instance, AuditLog.Action.CREATED, {})
        return
    old = getattr(instance, "_audit_old", None)
    if old is None:
        return
    new = _snapshot(instance)
    changes = {name: [old[name], value] for name, value in new.items() if old.get(name) != value}
    if changes:
        _write(instance, AuditLog.Action.UPDATED, changes)


def log_delete(sender, instance, **kwargs):
    _write(instance, AuditLog.Action.DELETED, {})


def log_labels(sender, instance, action, reverse, pk_set, **kwargs):
    """Labels added to / removed from a task (`task.labels.add(...)`)."""
    if reverse or action not in ("post_add", "post_remove") or not pk_set:
        return
    Label = apps.get_model("tasks", "Label")
    names = sorted(Label.objects.filter(pk__in=pk_set).values_list("name", flat=True))
    key = "added" if action == "post_add" else "removed"
    _write(instance, AuditLog.Action.UPDATED, {"labels": {key: names}})


def connect_signals():
    """Called once from `AuditsConfig.ready()`."""
    for label in AUDITED_MODELS:
        model = apps.get_model(label)
        uid = f"audit-{label}"
        pre_save.connect(remember_old_values, sender=model, dispatch_uid=f"{uid}-pre-save")
        post_save.connect(log_save, sender=model, dispatch_uid=f"{uid}-post-save")
        post_delete.connect(log_delete, sender=model, dispatch_uid=f"{uid}-post-delete")

    Task = apps.get_model("tasks", "Task")
    m2m_changed.connect(log_labels, sender=Task.labels.through, dispatch_uid="audit-task-labels")
    request_finished.connect(_clear_actor, dispatch_uid="audit-clear-actor")
