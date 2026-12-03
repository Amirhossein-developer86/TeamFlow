from rest_framework import permissions
from rest_framework.exceptions import NotFound, PermissionDenied

from .middleware import get_tenant_header_name
from .models import Membership

ORGANIZATION_URL_KWARG = "organization_id"

ADMIN_ROLES = (Membership.Role.OWNER, Membership.Role.ADMIN)
OWNER_ROLES = (Membership.Role.OWNER,)

# A path like /organizations/99999999999999999999/ must be a clean 404, not a DB error.
_MAX_BIGINT = 2**63 - 1

_UNSET = object()


def resolve_membership(request, view):
    """
    Return the membership of ``request.user`` in the tenant of this request.

    The tenant comes from the ``organization_id`` URL kwarg when the view has
    one, otherwise from the tenant header (``request.organization``, set by
    ``TenantMiddleware``).

    Anyone who is not a member of the tenant gets the same answer as if the
    tenant did not exist (404 for URLs, 403 for the header), so organization
    ids cannot be probed. On success it sets ``request.membership`` and
    ``request.tenant`` and caches the result for the rest of the request.
    """
    cached = getattr(request, "_tenant_membership", _UNSET)
    if cached is not _UNSET:
        return cached

    organization_id = getattr(view, "kwargs", {}).get(ORGANIZATION_URL_KWARG)
    if organization_id is not None:
        if int(organization_id) > _MAX_BIGINT:
            raise NotFound("Organization not found.")
        membership = (
            Membership.objects.select_related("organization")
            .filter(
                user=request.user,
                organization_id=organization_id,
                organization__is_active=True,
            )
            .first()
        )
        if membership is None:
            raise NotFound("Organization not found.")
    else:
        organization = getattr(request, "organization", None)
        membership = None
        if organization is not None:
            membership = (
                Membership.objects.select_related("organization")
                .filter(user=request.user, organization=organization)
                .first()
            )
        if membership is None:
            raise PermissionDenied(
                f"A valid {get_tenant_header_name()} header of an organization "
                "you belong to is required."
            )

    request.membership = membership
    request.tenant = membership.organization
    request._tenant_membership = membership
    return membership


class IsOrganizationMember(permissions.BasePermission):
    """The user must be a member (any role) of the tenant of the request."""

    allowed_roles = None  # None = every role
    message = "You do not have permission to perform this action in this organization."

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        membership = resolve_membership(request, view)
        return self.allowed_roles is None or membership.role in self.allowed_roles


class IsOrganizationAdmin(IsOrganizationMember):
    """Owners and admins of the tenant only."""

    allowed_roles = ADMIN_ROLES


class IsOrganizationOwner(IsOrganizationMember):
    """Owners of the tenant only."""

    allowed_roles = OWNER_ROLES


class IsOrganizationAdminOrReadOnly(IsOrganizationMember):
    """Any member can read; only owners and admins can write."""

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        membership = resolve_membership(request, view)
        if request.method in permissions.SAFE_METHODS:
            return True
        return membership.role in ADMIN_ROLES


class IsSameTenant(permissions.BasePermission):
    """
    Object-level guard for tenant-owned objects (anything inheriting from
    ``TenantModel``): the object must belong to the tenant of the request.
    Use it together with one of the classes above.
    """

    def has_object_permission(self, request, view, obj):
        membership = resolve_membership(request, view)
        organization_id = getattr(obj, "organization_id", None)
        if organization_id is None and hasattr(obj, "memberships"):
            organization_id = obj.pk  # the Organization itself
        return organization_id == membership.organization_id
