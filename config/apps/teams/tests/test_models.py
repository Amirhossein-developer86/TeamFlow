from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.models import User
from apps.organizations.models import Membership, Organization
from apps.teams.models import Team, TeamMembership

TeamRole = TeamMembership.Role


class TeamModelTests(TestCase):
    def setUp(self):
        self.org_a = Organization.objects.create(name="A")
        self.org_b = Organization.objects.create(name="B")

    def test_str(self):
        self.assertEqual(str(Team(name="Backend")), "Backend")

    def test_name_is_unique_inside_an_organization(self):
        Team.objects.create(organization=self.org_a, name="Backend")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Team.objects.create(organization=self.org_a, name="Backend")

    def test_same_name_is_allowed_in_another_organization(self):
        Team.objects.create(organization=self.org_a, name="Backend")
        Team.objects.create(organization=self.org_b, name="Backend")
        self.assertEqual(Team.objects.count(), 2)

    def test_for_organization_returns_only_that_tenant(self):
        team_a = Team.objects.create(organization=self.org_a, name="One")
        team_b = Team.objects.create(organization=self.org_b, name="Two")
        self.assertEqual(list(Team.objects.for_organization(self.org_a)), [team_a])
        self.assertEqual(list(Team.objects.for_organization(self.org_b)), [team_b])

    def test_reverse_accessor_from_organization(self):
        team = Team.objects.create(organization=self.org_a, name="One")
        self.assertEqual(list(self.org_a.teams_team_set.all()), [team])

    def test_deleting_organization_deletes_its_teams(self):
        Team.objects.create(organization=self.org_a, name="One")
        self.org_a.delete()
        self.assertEqual(Team.objects.count(), 0)

    def test_deleting_creator_keeps_the_team(self):
        creator = User.objects.create_user(email="c@example.com", password="x")
        team = Team.objects.create(organization=self.org_a, name="One", created_by=creator)
        creator.delete()
        team.refresh_from_db()
        self.assertIsNone(team.created_by)


class TeamMembershipModelTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="A")
        self.team = Team.objects.create(organization=self.org, name="Backend")
        self.user = User.objects.create_user(email="u@example.com", password="x")

    def test_default_role_is_member(self):
        membership = TeamMembership.objects.create(team=self.team, user=self.user)
        self.assertEqual(membership.role, TeamRole.MEMBER)

    def test_all_four_roles_exist(self):
        self.assertEqual(
            [value for value, _ in TeamMembership.Role.choices],
            ["owner", "admin", "member", "viewer"],
        )

    def test_user_can_join_a_team_only_once(self):
        TeamMembership.objects.create(team=self.team, user=self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TeamMembership.objects.create(team=self.team, user=self.user)

    def test_user_can_be_in_several_teams(self):
        other = Team.objects.create(organization=self.org, name="Frontend")
        TeamMembership.objects.create(team=self.team, user=self.user, role=TeamRole.OWNER)
        TeamMembership.objects.create(team=other, user=self.user, role=TeamRole.VIEWER)
        self.assertEqual(self.user.team_memberships.count(), 2)

    def test_deleting_team_deletes_its_memberships(self):
        TeamMembership.objects.create(team=self.team, user=self.user)
        self.team.delete()
        self.assertEqual(TeamMembership.objects.count(), 0)
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())


class LeavingOrganizationSignalTests(TestCase):
    """Losing the organization membership removes the team roles in that organization only."""

    def setUp(self):
        self.org_a = Organization.objects.create(name="A")
        self.org_b = Organization.objects.create(name="B")
        self.team_a = Team.objects.create(organization=self.org_a, name="Backend")
        self.team_b = Team.objects.create(organization=self.org_b, name="Backend")
        self.user = User.objects.create_user(email="u@example.com", password="x")
        self.other = User.objects.create_user(email="o@example.com", password="x")
        self.org_membership_a = Membership.objects.create(organization=self.org_a, user=self.user)
        Membership.objects.create(organization=self.org_b, user=self.user)
        Membership.objects.create(organization=self.org_a, user=self.other)
        TeamMembership.objects.create(team=self.team_a, user=self.user)
        TeamMembership.objects.create(team=self.team_b, user=self.user)
        TeamMembership.objects.create(team=self.team_a, user=self.other)

    def test_team_roles_of_that_organization_are_removed(self):
        self.org_membership_a.delete()
        self.assertFalse(TeamMembership.objects.filter(team=self.team_a, user=self.user).exists())

    def test_other_organizations_and_other_users_are_untouched(self):
        self.org_membership_a.delete()
        self.assertTrue(TeamMembership.objects.filter(team=self.team_b, user=self.user).exists())
        self.assertTrue(TeamMembership.objects.filter(team=self.team_a, user=self.other).exists())

    def test_roles_do_not_come_back_when_the_user_rejoins(self):
        self.org_membership_a.delete()
        Membership.objects.create(organization=self.org_a, user=self.user)
        self.assertFalse(TeamMembership.objects.filter(team=self.team_a, user=self.user).exists())

    def test_deleting_the_whole_organization_works(self):
        self.org_a.delete()
        self.assertEqual(TeamMembership.objects.filter(team=self.team_b).count(), 1)
        self.assertFalse(Team.objects.filter(pk=self.team_a.pk).exists())
