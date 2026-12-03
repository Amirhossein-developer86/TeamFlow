from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from django.urls import get_resolver
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.organizations.permissions import (
    IsOrganizationAdmin,
    IsOrganizationAdminOrReadOnly,
    IsOrganizationMember,
    IsOrganizationOwner,
    IsSameTenant,
    resolve_membership,
)

from .base import Role, TenantAPITestCase


class PermissionTestCase(TenantAPITestCase):
    """Calls the permission classes directly with a hand-made request and view."""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.owner = self.make_user("owner@example.com")
        self.admin = self.make_user("admin@example.com")
        self.member = self.make_user("member@example.com")
        self.outsider = self.make_user("outsider@example.com")
        self.org = self.make_org("Acme", owner=self.owner)
        self.add_member(self.org, self.admin, Role.ADMIN)
        self.add_member(self.org, self.member, Role.MEMBER)

    def make_request(self, user, method="get", organization=None):
        django_request = getattr(self.factory, method)("/")
        django_request.organization = organization  # what TenantMiddleware sets
        request = Request(django_request)
        request.user = user
        return request

    @staticmethod
    def make_view(organization_id=None):
        kwargs = {} if organization_id is None else {"organization_id": organization_id}
        return SimpleNamespace(kwargs=kwargs)


class ResolveMembershipTests(PermissionTestCase):
    def test_from_url_kwarg(self):
        request = self.make_request(self.member)
        membership = resolve_membership(request, self.make_view(self.org.pk))
        self.assertEqual(membership.user, self.member)
        self.assertEqual(membership.role, Role.MEMBER)
        self.assertEqual(request.tenant, self.org)
        self.assertEqual(request.membership, membership)

    def test_from_header_organization(self):
        request = self.make_request(self.admin, organization=self.org)
        membership = resolve_membership(request, self.make_view())
        self.assertEqual(membership.role, Role.ADMIN)

    def test_non_member_with_url_kwarg_gets_not_found(self):
        request = self.make_request(self.outsider)
        with self.assertRaises(NotFound):
            resolve_membership(request, self.make_view(self.org.pk))

    def test_unknown_organization_in_url_gets_not_found(self):
        request = self.make_request(self.member)
        with self.assertRaises(NotFound):
            resolve_membership(request, self.make_view(999999))

    def test_huge_organization_id_in_url_gets_not_found(self):
        request = self.make_request(self.member)
        with self.assertRaises(NotFound):
            resolve_membership(request, self.make_view(10**30))

    def test_inactive_organization_in_url_gets_not_found(self):
        self.org.is_active = False
        self.org.save()
        request = self.make_request(self.owner)
        with self.assertRaises(NotFound):
            resolve_membership(request, self.make_view(self.org.pk))

    def test_non_member_with_header_is_denied(self):
        request = self.make_request(self.outsider, organization=self.org)
        with self.assertRaises(PermissionDenied):
            resolve_membership(request, self.make_view())

    def test_missing_header_is_denied(self):
        request = self.make_request(self.member, organization=None)
        with self.assertRaises(PermissionDenied):
            resolve_membership(request, self.make_view())

    def test_result_is_cached_per_request(self):
        request = self.make_request(self.member)
        view = self.make_view(self.org.pk)
        with self.assertNumQueries(1):
            first = resolve_membership(request, view)
            second = resolve_membership(request, view)
        self.assertIs(first, second)


class RolePermissionTests(PermissionTestCase):
    def check(self, permission_class, user, method="get"):
        request = self.make_request(user, method=method)
        return permission_class().has_permission(request, self.make_view(self.org.pk))

    def test_is_organization_member(self):
        for user in (self.owner, self.admin, self.member):
            self.assertTrue(self.check(IsOrganizationMember, user))

    def test_is_organization_admin(self):
        self.assertTrue(self.check(IsOrganizationAdmin, self.owner))
        self.assertTrue(self.check(IsOrganizationAdmin, self.admin))
        self.assertFalse(self.check(IsOrganizationAdmin, self.member))

    def test_is_organization_owner(self):
        self.assertTrue(self.check(IsOrganizationOwner, self.owner))
        self.assertFalse(self.check(IsOrganizationOwner, self.admin))
        self.assertFalse(self.check(IsOrganizationOwner, self.member))

    def test_admin_or_read_only(self):
        self.assertTrue(self.check(IsOrganizationAdminOrReadOnly, self.member, "get"))
        self.assertFalse(self.check(IsOrganizationAdminOrReadOnly, self.member, "post"))
        self.assertFalse(
            self.check(IsOrganizationAdminOrReadOnly, self.member, "delete")
        )
        self.assertTrue(self.check(IsOrganizationAdminOrReadOnly, self.admin, "patch"))
        self.assertTrue(self.check(IsOrganizationAdminOrReadOnly, self.owner, "delete"))

    def test_outsider_never_passes(self):
        for permission_class in (
            IsOrganizationMember,
            IsOrganizationAdmin,
            IsOrganizationOwner,
        ):
            with self.assertRaises(NotFound):
                self.check(permission_class, self.outsider)

    def test_anonymous_user_is_rejected(self):
        for permission_class in (
            IsOrganizationMember,
            IsOrganizationAdmin,
            IsOrganizationOwner,
            IsOrganizationAdminOrReadOnly,
        ):
            self.assertFalse(self.check(permission_class, AnonymousUser()))


class IsSameTenantTests(PermissionTestCase):
    def test_object_of_same_tenant_is_allowed(self):
        request = self.make_request(self.member)
        obj = SimpleNamespace(organization_id=self.org.pk)
        self.assertTrue(
            IsSameTenant().has_object_permission(
                request, self.make_view(self.org.pk), obj
            )
        )

    def test_object_of_another_tenant_is_denied(self):
        other = self.make_org("Other")
        request = self.make_request(self.member)
        obj = SimpleNamespace(organization_id=other.pk)
        self.assertFalse(
            IsSameTenant().has_object_permission(
                request, self.make_view(self.org.pk), obj
            )
        )

    def test_organization_object_itself(self):
        other = self.make_org("Other")
        request = self.make_request(self.member)
        view = self.make_view(self.org.pk)
        self.assertTrue(IsSameTenant().has_object_permission(request, view, self.org))
        self.assertFalse(IsSameTenant().has_object_permission(request, view, other))


# The only endpoints that may be used without a token (login, registration, e-mail links ...).
PUBLIC_VIEWS = {
    "RegisterView",
    "LoginView",
    "RefreshView",
    "LogoutView",
    "VerifyEmailView",
    "ResendVerificationView",
    "PasswordResetRequestView",
    "PasswordResetConfirmView",
}


def project_view_classes():
    """Every view class of the apps that is routed in the URL configuration."""
    found = set()

    def walk(patterns):
        for pattern in patterns:
            if hasattr(pattern, "url_patterns"):  # include(...)
                walk(pattern.url_patterns)
                continue
            view = getattr(pattern.callback, "cls", None) or getattr(
                pattern.callback, "view_class", None
            )
            if (
                view is not None
                and view.__module__.startswith("apps.")
                and hasattr(view, "permission_classes")
            ):
                found.add(view)

    walk(get_resolver().url_patterns)
    return found


class EveryEndpointIsProtectedTests(SimpleTestCase):
    """
    A safety net: a new endpoint is protected by default (`IsAuthenticated` is the default
    permission class) and this test fails if somebody makes one public by mistake.
    """

    def public(self, view):
        return not view.permission_classes or any(
            issubclass(permission, AllowAny) for permission in view.permission_classes
        )

    def test_the_views_were_found(self):
        self.assertGreaterEqual(len(project_view_classes()), 15)

    def test_only_the_expected_endpoints_are_public(self):
        public = {view.__name__ for view in project_view_classes() if self.public(view)}
        self.assertEqual(public, PUBLIC_VIEWS)

    def test_every_other_endpoint_requires_a_login(self):
        for view in project_view_classes():
            if view.__name__ not in PUBLIC_VIEWS:
                names = [permission.__name__ for permission in view.permission_classes]
                self.assertIn("IsAuthenticated", names, view.__name__)

    def test_the_public_endpoints_have_a_rate_limit_of_their_own(self):
        for view in project_view_classes():
            if view.__name__ in PUBLIC_VIEWS - {
                "LogoutView"
            }:  # logout needs the secret refresh token
                self.assertTrue(getattr(view, "throttle_scope", None), view.__name__)
