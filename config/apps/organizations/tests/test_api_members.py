from apps.organizations.models import Membership

from .base import Role, TenantAPITestCase


class MembersTestCase(TenantAPITestCase):
    def setUp(self):
        self.owner = self.make_user("owner@example.com")
        self.admin = self.make_user("admin@example.com")
        self.member = self.make_user("member@example.com")
        self.outsider = self.make_user("outsider@example.com")
        self.org = self.make_org("Acme", owner=self.owner)
        self.admin_membership = self.add_member(self.org, self.admin, Role.ADMIN)
        self.member_membership = self.add_member(self.org, self.member, Role.MEMBER)
        self.owner_membership = Membership.objects.get(
            organization=self.org, user=self.owner
        )
        self.list_endpoint = self.members_url(self.org.pk)

    def member_endpoint(self, membership):
        return self.member_url(self.org.pk, membership.pk)


class MemberListTests(MembersTestCase):
    def test_requires_authentication(self):
        self.assertEqual(self.client.get(self.list_endpoint).status_code, 401)

    def test_every_member_can_list(self):
        for user in (self.owner, self.admin, self.member):
            self.act_as(user)
            response = self.client.get(self.list_endpoint)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                {item["user"]["email"]: item["role"] for item in response.data},
                {
                    "owner@example.com": Role.OWNER,
                    "admin@example.com": Role.ADMIN,
                    "member@example.com": Role.MEMBER,
                },
            )

    def test_user_data_is_limited(self):
        self.act_as(self.member)
        user_data = self.client.get(self.list_endpoint).data[0]["user"]
        self.assertEqual(set(user_data), {"id", "email", "first_name", "last_name"})

    def test_non_member_gets_404(self):
        self.act_as(self.outsider)
        self.assertEqual(self.client.get(self.list_endpoint).status_code, 404)

    def test_list_is_efficient(self):
        # no N+1: the number of queries does not grow with the number of members
        for index in range(5):
            self.add_member(self.org, self.make_user(f"extra{index}@example.com"))
        self.act_as(self.member)
        with self.assertNumQueries(2):  # membership check + members (with users)
            self.assertEqual(self.client.get(self.list_endpoint).status_code, 200)


class AddMemberTests(MembersTestCase):
    def setUp(self):
        super().setUp()
        self.newcomer = self.make_user("new@example.com")

    def test_owner_can_add_member(self):
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint, {"email": "new@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["role"], Role.MEMBER)
        self.assertEqual(response.data["user"]["email"], "new@example.com")
        self.assertTrue(
            Membership.objects.filter(
                organization=self.org, user=self.newcomer
            ).exists()
        )

    def test_owner_can_add_admin(self):
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint,
            {"email": "new@example.com", "role": Role.ADMIN},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["role"], Role.ADMIN)

    def test_admin_can_add_plain_member(self):
        self.act_as(self.admin)
        response = self.client.post(
            self.list_endpoint, {"email": "new@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 201)

    def test_admin_cannot_add_admin_or_owner(self):
        self.act_as(self.admin)
        for role in (Role.ADMIN, Role.OWNER):
            response = self.client.post(
                self.list_endpoint,
                {"email": "new@example.com", "role": role},
                format="json",
            )
            self.assertEqual(response.status_code, 403)
        self.assertFalse(Membership.objects.filter(user=self.newcomer).exists())

    def test_member_cannot_add(self):
        self.act_as(self.member)
        response = self.client.post(
            self.list_endpoint, {"email": "new@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Membership.objects.filter(user=self.newcomer).exists())

    def test_non_member_cannot_add(self):
        self.act_as(self.outsider)
        response = self.client.post(
            self.list_endpoint, {"email": "new@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Membership.objects.filter(user=self.newcomer).exists())

    def test_email_is_case_insensitive(self):
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint, {"email": "  NEW@Example.com "}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)

    def test_unknown_email(self):
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint, {"email": "ghost@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)

    def test_inactive_user_cannot_be_added(self):
        self.newcomer.is_active = False
        self.newcomer.save()
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint, {"email": "new@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_already_a_member(self):
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint, {"email": "member@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Membership.objects.filter(organization=self.org).count(), 3)

    def test_invalid_role(self):
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint,
            {"email": "new@example.com", "role": "superuser"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_email_is_required(self):
        self.act_as(self.owner)
        self.assertEqual(
            self.client.post(self.list_endpoint, {}, format="json").status_code, 400
        )

    def test_user_of_another_organization_can_be_added_here(self):
        # a user may belong to several tenants; memberships stay independent
        other_org = self.make_org("Other", owner=self.newcomer)
        self.act_as(self.owner)
        response = self.client.post(
            self.list_endpoint, {"email": "new@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Membership.objects.filter(user=self.newcomer).count(), 2)
        self.assertEqual(
            Membership.objects.get(organization=other_org, user=self.newcomer).role,
            Role.OWNER,
        )


class MemberDetailTests(MembersTestCase):
    def test_member_can_read_a_membership(self):
        self.act_as(self.member)
        response = self.client.get(self.member_endpoint(self.admin_membership))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["role"], Role.ADMIN)
        self.assertEqual(response.data["user"]["email"], "admin@example.com")

    def test_non_member_gets_404(self):
        self.act_as(self.outsider)
        self.assertEqual(
            self.client.get(self.member_endpoint(self.member_membership)).status_code,
            404,
        )

    def test_unknown_membership_gets_404(self):
        self.act_as(self.owner)
        self.assertEqual(
            self.client.get(self.member_url(self.org.pk, 999999)).status_code, 404
        )


class UpdateMemberRoleTests(MembersTestCase):
    def patch_role(self, membership, role):
        return self.client.patch(
            self.member_endpoint(membership), {"role": role}, format="json"
        )

    def test_owner_can_change_role(self):
        self.act_as(self.owner)
        response = self.patch_role(self.member_membership, Role.ADMIN)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["role"], Role.ADMIN)
        self.member_membership.refresh_from_db()
        self.assertEqual(self.member_membership.role, Role.ADMIN)

    def test_owner_can_promote_to_owner(self):
        self.act_as(self.owner)
        self.assertEqual(
            self.patch_role(self.admin_membership, Role.OWNER).status_code, 200
        )

    def test_admin_cannot_change_roles(self):
        self.act_as(self.admin)
        self.assertEqual(
            self.patch_role(self.member_membership, Role.ADMIN).status_code, 403
        )
        self.assertEqual(
            self.patch_role(self.admin_membership, Role.OWNER).status_code, 403
        )
        self.admin_membership.refresh_from_db()
        self.assertEqual(self.admin_membership.role, Role.ADMIN)

    def test_member_cannot_change_roles(self):
        self.act_as(self.member)
        self.assertEqual(
            self.patch_role(self.member_membership, Role.OWNER).status_code, 403
        )
        self.member_membership.refresh_from_db()
        self.assertEqual(self.member_membership.role, Role.MEMBER)

    def test_non_member_gets_404(self):
        self.act_as(self.outsider)
        self.assertEqual(
            self.patch_role(self.member_membership, Role.ADMIN).status_code, 404
        )

    def test_invalid_role(self):
        self.act_as(self.owner)
        self.assertEqual(
            self.patch_role(self.member_membership, "superuser").status_code, 400
        )
        self.assertEqual(
            self.client.patch(
                self.member_endpoint(self.member_membership), {}, format="json"
            ).status_code,
            400,
        )

    def test_last_owner_cannot_be_demoted(self):
        self.act_as(self.owner)
        response = self.patch_role(self.owner_membership, Role.ADMIN)
        self.assertEqual(response.status_code, 400)
        self.owner_membership.refresh_from_db()
        self.assertEqual(self.owner_membership.role, Role.OWNER)

    def test_owner_can_step_down_when_another_owner_exists(self):
        self.act_as(self.owner)
        self.patch_role(self.admin_membership, Role.OWNER)
        response = self.patch_role(self.owner_membership, Role.MEMBER)
        self.assertEqual(response.status_code, 200)
        self.owner_membership.refresh_from_db()
        self.assertEqual(self.owner_membership.role, Role.MEMBER)

    def test_setting_the_same_owner_role_is_fine(self):
        self.act_as(self.owner)
        self.assertEqual(
            self.patch_role(self.owner_membership, Role.OWNER).status_code, 200
        )

    def test_put_is_not_allowed(self):
        self.act_as(self.owner)
        response = self.client.put(
            self.member_endpoint(self.member_membership),
            {"role": Role.ADMIN},
            format="json",
        )
        self.assertEqual(response.status_code, 405)


class RemoveMemberTests(MembersTestCase):
    def remove(self, membership):
        return self.client.delete(self.member_endpoint(membership))

    def test_owner_can_remove_anyone_but_the_last_owner(self):
        self.act_as(self.owner)
        self.assertEqual(self.remove(self.admin_membership).status_code, 204)
        self.assertEqual(self.remove(self.member_membership).status_code, 204)
        self.assertEqual(self.remove(self.owner_membership).status_code, 400)
        self.assertEqual(Membership.objects.filter(organization=self.org).count(), 1)

    def test_admin_can_remove_plain_member(self):
        self.act_as(self.admin)
        self.assertEqual(self.remove(self.member_membership).status_code, 204)
        self.assertFalse(
            Membership.objects.filter(pk=self.member_membership.pk).exists()
        )

    def test_admin_cannot_remove_admin_or_owner(self):
        other_admin = self.add_member(
            self.org, self.make_user("admin2@example.com"), Role.ADMIN
        )
        self.act_as(self.admin)
        self.assertEqual(self.remove(other_admin).status_code, 403)
        self.assertEqual(self.remove(self.owner_membership).status_code, 403)
        self.assertTrue(Membership.objects.filter(pk=other_admin.pk).exists())
        self.assertTrue(Membership.objects.filter(pk=self.owner_membership.pk).exists())

    def test_member_cannot_remove_others(self):
        self.act_as(self.member)
        self.assertEqual(self.remove(self.admin_membership).status_code, 403)
        self.assertTrue(Membership.objects.filter(pk=self.admin_membership.pk).exists())

    def test_member_can_leave(self):
        self.act_as(self.member)
        self.assertEqual(self.remove(self.member_membership).status_code, 204)
        self.assertFalse(
            Membership.objects.filter(pk=self.member_membership.pk).exists()
        )

    def test_admin_can_leave(self):
        self.act_as(self.admin)
        self.assertEqual(self.remove(self.admin_membership).status_code, 204)

    def test_last_owner_cannot_leave(self):
        self.act_as(self.owner)
        response = self.remove(self.owner_membership)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Membership.objects.filter(pk=self.owner_membership.pk).exists())

    def test_owner_can_leave_when_another_owner_exists(self):
        self.admin_membership.role = Role.OWNER
        self.admin_membership.save()
        self.act_as(self.owner)
        self.assertEqual(self.remove(self.owner_membership).status_code, 204)

    def test_non_member_gets_404(self):
        self.act_as(self.outsider)
        self.assertEqual(self.remove(self.member_membership).status_code, 404)
        self.assertTrue(
            Membership.objects.filter(pk=self.member_membership.pk).exists()
        )

    def test_removed_user_loses_access(self):
        self.act_as(self.owner)
        self.remove(self.member_membership)
        self.act_as(self.member)
        self.assertEqual(self.client.get(self.detail_url(self.org.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.list_url()).data, [])
