from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied

from apps.audits.signals import set_actor
from apps.organizations.permissions import resolve_membership
from apps.teams.permissions import (
    ALL_ROLES,
    Role,
    get_effective_role,
    get_policy_action,
)

# ---------------------------------------------------------------------------
# Policy based access control for projects, columns, tasks, labels, comments and attachments.
#
# Same idea as `apps.teams.permissions.TEAM_POLICY`: the table says what a
# *team role* may do; the views only name the action (`policy_actions`).
# The role is the effective role of the user in the team that owns the project
# (organization owners/admins act as owner of every team).
# ---------------------------------------------------------------------------

WRITERS = (Role.OWNER, Role.ADMIN, Role.MEMBER)  # everybody except viewers
MANAGERS = (Role.OWNER, Role.ADMIN)

PROJECT_POLICY = {
    "project.view": ALL_ROLES,
    "project.create": MANAGERS,
    "project.update": MANAGERS,
    "project.delete": (Role.OWNER,),
    "column.view": ALL_ROLES,
    "column.manage": MANAGERS,  # create / rename / reorder / delete columns
    "task.view": ALL_ROLES,
    "task.create": WRITERS,
    "task.update": WRITERS,
    "task.move": WRITERS,
    "task.delete": MANAGERS,
    "task.delete_own": WRITERS,  # a member may delete the tasks he created himself
    "label.view": ALL_ROLES,
    "label.manage": WRITERS,
    "comment.view": ALL_ROLES,
    "comment.create": WRITERS,
    "comment.update": (),  # nobody edits somebody else's comment ...
    "comment.update_own": WRITERS,  # ... the author edits his own
    "comment.delete": MANAGERS,
    "comment.delete_own": WRITERS,
    "attachment.view": ALL_ROLES,  # list, details and download
    "attachment.create": WRITERS,
    "attachment.delete": MANAGERS,
    "attachment.delete_own": WRITERS,  # whoever uploaded a file may remove it
}

# Actions that change for the person who created the object:
# action -> (attribute with the creator's id, action that applies to the creator).
CREATOR_ACTIONS = {
    "task.delete": ("created_by_id", "task.delete_own"),
    "comment.update": ("author_id", "comment.update_own"),
    "comment.delete": ("author_id", "comment.delete_own"),
    "attachment.delete": ("uploaded_by_id", "attachment.delete_own"),
}


def can(request, team, action):
    role = get_effective_role(request, team)
    return role is not None and role in PROJECT_POLICY.get(action, ())


def require(
    request, team, action, message="You do not have permission to perform this action."
):
    """Used by serializers for actions whose team is only known from the request body."""
    if not can(request, team, action):
        raise PermissionDenied(message)


def get_team(obj):
    """The team that owns a Project, Column, Task, Label, Comment or Attachment."""
    if hasattr(obj, "team"):
        return obj.team
    if hasattr(obj, "project"):
        return obj.project.team
    return obj.task.project.team  # a comment or an attachment


class ProjectPolicyPermission(permissions.BasePermission):
    """
    Used by every project / column / task / label endpoint. The view declares
    ``policy_actions``, e.g. ``{"GET": "task.view", "PATCH": "task.update"}``.

    * ``has_permission``: the user must be a member of the tenant of the request.
    * ``has_object_permission``: the object must belong to the tenant and the
      policy must allow the action for the user's role in the object's team.

    Endpoints that create something name the team/project only in the body, so
    their serializers call ``require()`` once the target is known.
    """

    message = "You do not have permission to perform this action in this team."

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False

        # A method the view does not support at all (e.g. PUT): let DRF answer 405.
        allowed_methods = getattr(view, "http_method_names", None)
        if allowed_methods is not None:
            method = request.method.lower()
            if method not in allowed_methods or not hasattr(view, method):
                return True

        resolve_membership(request, view)  # 403 unless the user belongs to the tenant
        set_actor(request.user)  # the audit log records who made the change
        return get_policy_action(view, request) is not None

    def has_object_permission(self, request, view, obj):
        action = get_policy_action(view, request)
        if action is None:
            return False

        # Object level tenant guard: never touch an object of another tenant.
        if obj.organization_id != request.tenant.pk:
            return False

        creator_action = CREATOR_ACTIONS.get(action)
        if creator_action and getattr(obj, creator_action[0], None) == request.user.id:
            action = creator_action[1]

        return can(request, get_team(obj), action)
