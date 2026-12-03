from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver

from apps.organizations.models import Membership, TenantModel

# Create your models here.


class Team(TenantModel):
    """
    A team inside one organization (tenant). The `organization` foreign key and
    `Team.objects.for_organization(org)` come from `TenantModel`.
    """

    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_teams",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="unique_team_name_per_organization"
            ),
        ]

    def __str__(self):
        return self.name


class TeamMembership(models.Model):
    """Links a user to a team with a role inside that team."""

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"
        VIEWER = "viewer", "Viewer"

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="team_memberships"
    )
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["team", "user"], name="unique_team_user"),
        ]
        indexes = [
            models.Index(fields=["team", "role"], name="teammembership_team_role_idx"),
        ]

    def __str__(self):
        return f"{self.user} in {self.team} ({self.role})"


@receiver(post_delete, sender=Membership)
def remove_team_memberships_when_leaving_organization(sender, instance, **kwargs):
    """
    A user who is removed from an organization must lose every team role in it,
    otherwise the old roles would come back if the user is added again later.
    """
    TeamMembership.objects.filter(
        team__organization_id=instance.organization_id, user_id=instance.user_id
    ).delete()
