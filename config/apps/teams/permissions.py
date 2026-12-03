from rest_framework import permissions

from apps.organizations.models import Membership as OrganizationMembership
from apps.organizations.permissions import ADMIN_ROLES as ORGANIZATION_ADMIN_ROLES
from apps.organizations.permissions import resolve_membership

from .models import TeamMembership

Role = TeamMembership.Role

ALL_ROLES = (Role.OWNER, Role.ADMIN, Role.MEMBER, Role.VIEWER)

# ---------------------------------------------------------------------------
# Policy based access control
#
# *What a team role may do* is declared in one table instead of being spread
# over `if role == ...` checks in the views. Views only name the action
# (`policy_actions`), the permission class below looks the action up here.
# To change who can do what, edit this table (and nothing else).
# ---------------------------------------------------------------------------

TEAM_POLICY = {
    "team.view": ALL_ROLES,
    "team.update": (Role.OWNER, Role.ADMIN),
    "team.delete": (Role.OWNER,),
    "member.view": ALL_ROLES,
    "member.add": (Role.OWNER, Role.ADMIN),
    "member.change_role": (Role.OWNER,),
    "member.remove": (Role.OWNER, Role.ADMIN),
    "member.leave": ALL_ROLES,  # removing yourself
}

# Actions that are not about one team yet, so they depend on the *organization* role.
ORGANIZATION_POLICY = {
    "team.create": ORGANIZATION_ADMIN_ROLES,
}

# A team admin may add and remove only these roles; owners can handle every role.
ADMIN_MANAGEABLE_ROLES = (Role.MEMBER, Role.VIEWER)


def get_policy_action(view, request):
    """
    The action a view declares for the HTTP method (HEAD/OPTIONS follow GET).
    A ViewSet can also name the policy of one of its own actions (for example
    ``"move": "task.move"``); that name wins over the HTTP method.
    """
    actions = view.policy_actions
    named = actions.get(getattr(view, "action", None))
    if named is not None:
        return named
    if request.method in permissions.SAFE_METHODS:
        return actions.get(request.method) or actions.get("GET")
    return actions.get(request.method)


def get_effective_role(request, team):
    """
    The role that counts for `request.user` inside `team`:

    * owners and admins of the *organization* act as owner of every team of that
      organization (even if they are not in the team),
    * everybody else has the role of their team membership,
    * ``None`` if the user has no access to the team.

    The answer is cached on the request.
    """
    cache = getattr(request, "_team_role_cache", None)
    if cache is None:
        cache = request._team_role_cache = {}
    if team.pk in cache:
        return cache[team.pk]

    organization_membership = getattr(request, "membership", None)
    if (
        organization_membership is None
        or organization_membership.organization_id != team.organization_id
    ):
        organization_membership = OrganizationMembership.objects.filter(
            user=request.user, organization_id=team.organization_id
        ).first()

    if organization_membership is None:
        role = None
    elif organization_membership.role in ORGANIZATION_ADMIN_ROLES:
        role = Role.OWNER
    else:
        role = (
            TeamMembership.objects.filter(team=team, user=request.user)
            .values_list("role", flat=True)
            .first()
        )
    cache[team.pk] = role
    return role


def can(request, team, action):
    """Does the policy allow `action` on `team` for the user of this request?"""
    role = get_effective_role(request, team)
    return role is not None and role in TEAM_POLICY.get(action, ())


class TeamPolicyPermission(permissions.BasePermission):
    """
    Used by every team endpoint. The view declares ``policy_actions``, e.g.
    ``{"GET": "team.view", "PATCH": "team.update"}``.

    * ``has_permission``: the user must be a member of the tenant (organization)
      of the request, and, for actions that are not about one team yet (creating
      a team), must have the organization role the policy asks for.
    * ``has_object_permission``: the Team (or TeamMembership) must belong to the
      tenant and the policy must allow the action for the user's role in it.
    """

    message = "You do not have permission to perform this action in this team."

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False

        # متدی که view واقعی اصلاً پشتیبانی نمی‌کند (مثل PUT): بگذار DRF خودش 405 بدهد
        allowed_methods = getattr(view, "http_method_names", None)
        if allowed_methods is not None:
            method = request.method.lower()
            if method not in allowed_methods or not hasattr(view, method):
                return True

        organization_membership = resolve_membership(request, view)
        action = get_policy_action(view, request)
        if action is None:
            return False
        allowed_roles = ORGANIZATION_POLICY.get(action)
        return allowed_roles is None or organization_membership.role in allowed_roles

    def has_object_permission(self, request, view, obj):
        action = get_policy_action(view, request)
        if action is None:
            return False

        if isinstance(obj, TeamMembership):
            team, target = obj.team, obj
        else:
            team, target = obj, None

        # Object level tenant guard: never touch an object of another tenant.
        if team.organization_id != request.tenant.pk:
            return False

        if (
            target is not None
            and action == "member.remove"
            and target.user_id == request.user.id
        ):
            action = "member.leave"

        role = get_effective_role(request, team)
        if role is None or role not in TEAM_POLICY.get(action, ()):
            return False

        if (
            target is not None
            and action == "member.remove"
            and role == Role.ADMIN
            and target.role not in ADMIN_MANAGEABLE_ROLES
        ):
            return False
        return True
