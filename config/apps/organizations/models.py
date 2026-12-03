from django.conf import settings
from django.db import models
from django.utils.text import slugify

# Create your models here.


# ---------------------------------------------------------------------------
# Tenant helpers
#
# Every tenant-owned model in the other apps (teams, projects, tasks, ...)
# should inherit from `TenantModel`. It adds the `organization` foreign key and
# a manager with `for_organization()` so that data filtering by tenant is
# always one explicit call away.
# ---------------------------------------------------------------------------


class TenantQuerySet(models.QuerySet):
    def for_organization(self, organization):
        """Only the rows that belong to the given organization (tenant)."""
        return self.filter(organization=organization)


TenantManager = models.Manager.from_queryset(TenantQuerySet)


class TenantModel(models.Model):
    """Abstract base for every model whose rows belong to one organization."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="%(app_label)s_%(class)s_set",
        related_query_name="%(app_label)s_%(class)s",
    )

    objects = TenantManager()

    class Meta:
        abstract = True


# ---------------------------------------------------------------------------
# Organization (the tenant)
# ---------------------------------------------------------------------------


class OrganizationQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def for_user(self, user):
        """Organizations the user is a member of (never leaks other tenants)."""
        return self.filter(pk__in=Membership.objects.filter(user=user).values("organization_id"))


class Organization(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=50, unique=True, blank=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_organizations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrganizationQuerySet.as_manager()

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self._generate_unique_slug()
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "slug"}
        super().save(*args, **kwargs)

    def _generate_unique_slug(self):
        base = slugify(self.name)[:40] or "org"
        # A purely numeric slug would be ambiguous with the organization id
        # when the tenant is resolved from the request header.
        if base.isdigit():
            base = f"org-{base}"
        slug, counter = base, 2
        while Organization.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            slug = f"{base}-{counter}"
            counter += 1
        return slug


class Membership(models.Model):
    """Links a user to an organization with a role."""

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="memberships"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships"
    )
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user"], name="unique_organization_user"
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "role"], name="membership_org_role_idx"),
        ]

    def __str__(self):
        return f"{self.user} @ {self.organization} ({self.role})"

    @property
    def is_owner(self):
        return self.role == self.Role.OWNER

    @property
    def has_admin_rights(self):
        """True for owners and admins."""
        return self.role in (self.Role.OWNER, self.Role.ADMIN)
