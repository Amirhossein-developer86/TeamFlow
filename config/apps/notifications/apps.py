from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.notifications'


    def ready(self):
        # Connect the signals that create the notifications.
        connect_signals()


# ---------------------------------------------------------------------------
# Signals
#
# * a task gets a new assignee         -> "task_assigned" for the new assignee,
# * a comment mentions somebody (m2m)  -> "comment_mention" for each new mention.
#
# The rows are created inside the transaction of the change (so they exist
# exactly when the change exists); only the delivery to the browser is left to
# Celery (`schedule_delivery` queues it once the transaction is committed).
# Models are imported inside the functions: this module is loaded before the
# app registry is ready.
# ---------------------------------------------------------------------------

_UNSET = object()


def _display_name(user):
    if user is None:
        return "Someone"
    return user.get_full_name() or user.email


def remember_old_assignee(sender, instance, raw=False, update_fields=None, **kwargs):
    """Before a task is saved: remember who was assigned to compare with after saving."""
    if raw:
        return
    if instance._state.adding:
        instance._old_assignee_id = None
    elif update_fields is not None and not {"assignee", "assignee_id"} & set(update_fields):
        instance._old_assignee_id = instance.assignee_id  # not part of this save
    else:
        instance._old_assignee_id = (
            sender._base_manager.filter(pk=instance.pk).values_list("assignee_id", flat=True).first()
        )


def notify_task_assigned(sender, instance, raw=False, **kwargs):
    from apps.audits.signals import get_actor

    from .models import Notification
    from .tasks import schedule_delivery

    old_assignee_id = instance.__dict__.pop("_old_assignee_id", _UNSET)
    if raw or old_assignee_id is _UNSET:
        return
    if instance.assignee_id is None or instance.assignee_id == old_assignee_id:
        return

    actor = get_actor()  # the user of the request (None: shell, Celery, ...)
    if actor is not None and actor.pk == instance.assignee_id:
        return  # assigning a task to yourself is not news

    notification = Notification.objects.create(
        organization_id=instance.organization_id,
        recipient_id=instance.assignee_id,
        actor=actor,
        type=Notification.Type.TASK_ASSIGNED,
        task=instance,
        message=f'{_display_name(actor)} assigned you the task "{instance.title}"'[:255],
    )
    schedule_delivery([notification.pk])


def notify_comment_mentions(sender, instance, action, reverse, pk_set, **kwargs):
    """`comment.mentions.set(...)`: only the people added now are notified (not on every edit)."""
    from .models import Notification
    from .tasks import schedule_delivery

    if reverse or action != "post_add" or not pk_set:
        return

    comment = instance
    task = comment.task
    actor = comment.author
    message = f'{_display_name(actor)} mentioned you in a comment on "{task.title}"'[:255]

    created = []
    for user_id in sorted(pk_set):
        if actor is not None and user_id == actor.pk:
            continue
        notification = Notification.objects.create(
            organization_id=comment.organization_id,
            recipient_id=user_id,
            actor=actor,
            type=Notification.Type.COMMENT_MENTION,
            task=task,
            comment=comment,
            message=message,
        )
        created.append(notification.pk)
    schedule_delivery(created)


def connect_signals():
    """Called once from `NotificationsConfig.ready()`."""
    from django.apps import apps
    from django.db.models.signals import m2m_changed, post_save, pre_save

    Task = apps.get_model("tasks", "Task")
    Comment = apps.get_model("comments", "Comment")

    pre_save.connect(remember_old_assignee, sender=Task, dispatch_uid="notify-task-pre-save")
    post_save.connect(notify_task_assigned, sender=Task, dispatch_uid="notify-task-assigned")
    m2m_changed.connect(
        notify_comment_mentions,
        sender=Comment.mentions.through,
        dispatch_uid="notify-comment-mentions",
    )
