from datetime import timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.audits.models import AuditLog
from apps.audits.signals import set_actor
from apps.organizations.models import Membership, Organization
from apps.projects.models import Project
from apps.tasks.models import Task
from apps.tasks.tests import base as task_tests

from .base import Role, TenantAPITestCase


class OrganizationCreateListAPITests(TenantAPITestCase):
    def setUp(self):
        self.user = self.make_user("user@example.com")

    def test_requires_authentication(self):
        self.assertEqual(self.client.get(self.list_url()).status_code, 401)
        self.assertEqual(self.client.post(self.list_url(), {"name": "X"}, format="json").status_code, 401)

    def test_create_makes_creator_the_owner(self):
        self.act_as(self.user)
        response = self.client.post(
            self.list_url(), {"name": "Acme", "description": "We build things"}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["name"], "Acme")
        self.assertEqual(response.data["slug"], "acme")
        self.assertEqual(response.data["my_role"], Role.OWNER)
        self.assertEqual(response.data["members_count"], 1)
        organization = Organization.objects.get(pk=response.data["id"])
        self.assertEqual(organization.created_by, self.user)
        membership = Membership.objects.get(organization=organization, user=self.user)
        self.assertEqual(membership.role, Role.OWNER)

    def test_name_is_required(self):
        self.act_as(self.user)
        self.assertEqual(self.client.post(self.list_url(), {}, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.list_url(), {"name": "   "}, format="json").status_code, 400)
        self.assertEqual(Organization.objects.count(), 0)

    def test_slug_and_is_active_cannot_be_set_by_client(self):
        self.act_as(self.user)
        response = self.client.post(
            self.list_url(), {"name": "Acme", "slug": "hacked", "is_active": False}, format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["slug"], "acme")
        self.assertTrue(response.data["is_active"])

    def test_two_organizations_with_same_name_get_different_slugs(self):
        self.act_as(self.user)
        first = self.client.post(self.list_url(), {"name": "Acme"}, format="json")
        second = self.client.post(self.list_url(), {"name": "Acme"}, format="json")
        self.assertNotEqual(first.data["slug"], second.data["slug"])

    def test_list_returns_only_my_active_organizations(self):
        mine = self.make_org("Mine", owner=self.user)
        joined = self.make_org("Joined", owner=self.make_user("boss@example.com"))
        self.add_member(joined, self.user, Role.MEMBER)
        self.make_org("Foreign", owner=self.make_user("other@example.com"))
        inactive = self.make_org("Inactive", owner=self.user)
        inactive.is_active = False
        inactive.save()

        self.act_as(self.user)
        response = self.client.get(self.list_url())
        self.assertEqual(response.status_code, 200)
        by_name = {item["name"]: item for item in response.data}
        self.assertEqual(set(by_name), {"Mine", "Joined"})
        self.assertEqual(by_name["Mine"]["my_role"], Role.OWNER)
        self.assertEqual(by_name["Joined"]["my_role"], Role.MEMBER)
        self.assertEqual(by_name["Joined"]["members_count"], 2)
        self.assertEqual(by_name["Mine"]["id"], mine.pk)

    def test_list_is_empty_without_memberships(self):
        self.act_as(self.user)
        self.assertEqual(self.client.get(self.list_url()).data, [])


class OrganizationDetailAPITests(TenantAPITestCase):
    def setUp(self):
        self.owner = self.make_user("owner@example.com")
        self.admin = self.make_user("admin@example.com")
        self.member = self.make_user("member@example.com")
        self.outsider = self.make_user("outsider@example.com")
        self.org = self.make_org("Acme", owner=self.owner)
        self.add_member(self.org, self.admin, Role.ADMIN)
        self.add_member(self.org, self.member, Role.MEMBER)
        self.url = self.detail_url(self.org.pk)

    def test_requires_authentication(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_every_member_can_read(self):
        for user, role in ((self.owner, Role.OWNER), (self.admin, Role.ADMIN), (self.member, Role.MEMBER)):
            self.act_as(user)
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["name"], "Acme")
            self.assertEqual(response.data["my_role"], role)
            self.assertEqual(response.data["members_count"], 3)

    def test_non_member_gets_404(self):
        self.act_as(self.outsider)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_unknown_organization_gets_404(self):
        self.act_as(self.owner)
        self.assertEqual(self.client.get(self.detail_url(999999)).status_code, 404)

    def test_inactive_organization_gets_404(self):
        self.org.is_active = False
        self.org.save()
        self.act_as(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_owner_and_admin_can_update(self):
        for user, name in ((self.owner, "By owner"), (self.admin, "By admin")):
            self.act_as(user)
            response = self.client.patch(self.url, {"name": name, "description": "d"}, format="json")
            self.assertEqual(response.status_code, 200, response.data)
            self.org.refresh_from_db()
            self.assertEqual(self.org.name, name)
            self.assertEqual(self.org.description, "d")

    def test_member_cannot_update(self):
        self.act_as(self.member)
        response = self.client.patch(self.url, {"name": "Hacked"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.org.refresh_from_db()
        self.assertEqual(self.org.name, "Acme")

    def test_non_member_cannot_update(self):
        self.act_as(self.outsider)
        response = self.client.patch(self.url, {"name": "Hacked"}, format="json")
        self.assertEqual(response.status_code, 404)
        self.org.refresh_from_db()
        self.assertEqual(self.org.name, "Acme")

    def test_slug_is_read_only_on_update(self):
        self.act_as(self.owner)
        self.client.patch(self.url, {"slug": "hacked"}, format="json")
        self.org.refresh_from_db()
        self.assertEqual(self.org.slug, "acme")

    def test_put_is_not_allowed(self):
        self.act_as(self.owner)
        self.assertEqual(self.client.put(self.url, {"name": "X"}, format="json").status_code, 405)

    def test_only_owner_can_delete(self):
        self.act_as(self.member)
        self.assertEqual(self.client.delete(self.url).status_code, 403)
        self.act_as(self.admin)
        self.assertEqual(self.client.delete(self.url).status_code, 403)
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

        self.act_as(self.owner)
        self.assertEqual(self.client.delete(self.url).status_code, 204)
        self.assertFalse(Organization.objects.filter(pk=self.org.pk).exists())
        self.assertFalse(Membership.objects.filter(organization_id=self.org.pk).exists())

    def test_non_member_cannot_delete(self):
        self.act_as(self.outsider)
        self.assertEqual(self.client.delete(self.url).status_code, 404)
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())


class CurrentOrganizationAPITests(TenantAPITestCase):
    """`/organizations/current/` is resolved by TenantMiddleware + the permission classes."""

    def setUp(self):
        self.user = self.make_user("user@example.com")
        self.org = self.make_org("Acme", owner=self.user)
        self.act_as(self.user)

    def test_by_id_header(self):
        response = self.client.get(self.current_url(), HTTP_X_ORGANIZATION=str(self.org.pk))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["id"], self.org.pk)
        self.assertEqual(response.data["my_role"], Role.OWNER)

    def test_by_slug_header(self):
        response = self.client.get(self.current_url(), HTTP_X_ORGANIZATION=self.org.slug)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.org.pk)

    def test_missing_header_is_denied(self):
        self.assertEqual(self.client.get(self.current_url()).status_code, 403)

    def test_requires_authentication(self):
        self.act_as(None)
        response = self.client.get(self.current_url(), HTTP_X_ORGANIZATION=str(self.org.pk))
        self.assertEqual(response.status_code, 401)

    def test_foreign_unknown_and_inactive_organizations_look_the_same(self):
        foreign = self.make_org("Foreign", owner=self.make_user("other@example.com"))
        inactive = self.make_org("Inactive", owner=self.user)
        inactive.is_active = False
        inactive.save()

        responses = [
            self.client.get(self.current_url(), HTTP_X_ORGANIZATION=value)
            for value in (str(foreign.pk), foreign.slug, "999999", "no-such-slug", str(inactive.pk))
        ]
        for response in responses:
            self.assertEqual(response.status_code, 403)
        self.assertEqual(len({str(response.data) for response in responses}), 1)

    def test_works_with_a_real_jwt_login(self):
        # end to end: login -> access token -> tenant header
        self.act_as(None)
        self.client.credentials()
        self.authenticate(self.user)
        response = self.client.get(self.current_url(), HTTP_X_ORGANIZATION=str(self.org.pk))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["name"], "Acme")


class ApiVersionTests(TenantAPITestCase):
    """The `v1` of /api/v1/ is the version of the API (URLPathVersioning)."""

    def setUp(self):
        self.user = self.make_user("user@example.com")
        self.act_as(self.user)

    def test_the_urls_carry_the_version(self):
        self.assertEqual(self.list_url(), "/api/v1/organizations/")

    def test_the_request_knows_its_version(self):
        response = self.client.get(self.list_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.renderer_context["request"].version, "v1")
        self.assertEqual(response.renderer_context["request"].versioning_scheme.__class__.__name__, "URLPathVersioning")

    def test_a_version_that_is_not_allowed_is_a_404(self):
        from rest_framework.test import APIRequestFactory, force_authenticate

        from apps.organizations.api.v1.views import OrganizationViewSet

        view = OrganizationViewSet.as_view({"get": "list"})
        for version, status in (("v1", 200), ("v2", 404), ("v0", 404)):
            request = APIRequestFactory().get("/")
            force_authenticate(request, user=self.user)
            self.assertEqual(view(request, version=version).status_code, status, version)

    def test_there_is_no_other_version_yet(self):
        self.assertEqual(self.client.get("/api/v2/organizations/").status_code, 404)
        self.assertEqual(self.client.get("/api/organizations/").status_code, 404)

    def test_the_settings_name_the_allowed_versions(self):
        from django.conf import settings

        self.assertEqual(settings.REST_FRAMEWORK["ALLOWED_VERSIONS"], ("v1",))
        self.assertEqual(settings.REST_FRAMEWORK["DEFAULT_VERSION"], "v1")


class OrganizationQueryParamsTests(TenantAPITestCase):
    """The query-string features of the list endpoints: search, ordering, pagination."""

    def setUp(self):
        self.user = self.make_user("user@example.com")
        for name in ("Acme", "Beta", "Gamma", "Delta"):
            self.make_org(name, owner=self.user)
        self.act_as(self.user)

    def names(self, query=""):
        return [item["name"] for item in self.client.get(self.list_url() + query).data]

    def test_ordered_by_name_by_default(self):
        self.assertEqual(self.names(), ["Acme", "Beta", "Delta", "Gamma"])

    def test_ordering(self):
        self.assertEqual(self.names("?ordering=-name"), ["Gamma", "Delta", "Beta", "Acme"])
        self.assertEqual(self.client.get(self.list_url() + "?ordering=secret").status_code, 400)

    def test_search(self):
        self.assertEqual(self.names("?q=gam"), ["Gamma"])

    def test_without_a_limit_the_list_is_a_plain_array(self):
        self.assertIsInstance(self.client.get(self.list_url()).data, list)

    def test_with_a_limit_it_is_a_page(self):
        data = self.client.get(self.list_url() + "?limit=3").data
        self.assertEqual((data["count"], len(data["results"])), (4, 3))
        self.assertIsNotNone(data["next"])
        second = self.client.get(self.list_url() + "?limit=3&offset=3").data
        self.assertEqual([o["name"] for o in second["results"]], ["Gamma"])
        self.assertIsNone(second["next"])

    def test_the_members_are_paginated_too(self):
        organization = Organization.objects.get(name="Acme")
        for index in range(4):
            self.add_member(organization, self.make_user(f"m{index}@example.com"))
        self.act_as(self.user)
        url = self.members_url(organization.pk)
        extra = {"HTTP_X_ORGANIZATION": str(organization.pk)}
        self.assertIsInstance(self.client.get(url, **extra).data, list)
        page = self.client.get(url + "?limit=2", **extra).data
        self.assertEqual((page["count"], len(page["results"])), (5, 2))


class DashboardAPITests(task_tests.TaskAPITestCase):
    """
    GET /organizations/<id>/dashboard/ (section 11): only the owner of the organization,
    and always the data of that one organization. Built on the company of the tasks tests
    (Acme: project "Website" with the columns To Do / In Progress / Done).
    """

    def get_dashboard(self, user=None, organization=None, query=""):
        self.act_as(user or self.org_owner)
        organization = organization or self.org
        return self.client.get(reverse("organizations:dashboard", args=[organization.pk]) + query)

    def as_user(self, user, action):
        """Run `action()` as the author of the changes (the audit log records the actor)."""
        set_actor(user)
        try:
            return action()
        finally:
            set_actor(None)

    # -- who may open it -------------------------------------------------------------------

    def test_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get(reverse("organizations:dashboard", args=[self.org.pk]))
        self.assertEqual(response.status_code, 401)

    def test_the_owner_can_open_it(self):
        self.assertEqual(self.get_dashboard().status_code, 200)

    def test_admins_and_members_get_403(self):
        for user in (self.org_admin, self.t_owner, self.t_member, self.t_viewer, self.plain):
            with self.subTest(user=user.email):
                self.assertEqual(self.get_dashboard(user).status_code, 403)

    def test_outsiders_get_404_like_for_a_missing_organization(self):
        self.assertEqual(self.get_dashboard(self.outsider).status_code, 404)
        self.act_as(self.org_owner)
        for organization_id in (999999, 99999999999999999999):
            response = self.client.get(reverse("organizations:dashboard", args=[organization_id]))
            self.assertEqual(response.status_code, 404, organization_id)

    def test_only_get_is_allowed(self):
        self.act_as(self.org_owner)
        url = reverse("organizations:dashboard", args=[self.org.pk])
        self.assertEqual(self.client.post(url, {}, format="json").status_code, 405)
        self.assertEqual(self.client.delete(url).status_code, 405)

    # -- the query string ------------------------------------------------------------------

    def test_wrong_parameters_are_a_400(self):
        for query in ("?days=0", "?days=366", "?days=abc", "?limit=0", "?limit=51", "?limit=x"):
            with self.subTest(query=query):
                self.assertEqual(self.get_dashboard(query=query).status_code, 400)

    def test_the_period_has_one_entry_per_day(self):
        data = self.get_dashboard().data
        today = timezone.localdate()
        self.assertEqual(data["period"]["days"], 30)
        self.assertEqual(data["period"]["to"], today)
        self.assertEqual(data["period"]["from"], today - timedelta(days=29))
        daily = data["activity"]["daily"]
        self.assertEqual(len(daily), 30)
        self.assertEqual(daily[-1]["date"], today.isoformat())

        one_day = self.get_dashboard(query="?days=1").data
        self.assertEqual([d["date"] for d in one_day["activity"]["daily"]], [today.isoformat()])

    # -- organization, projects ------------------------------------------------------------

    def test_an_organization_without_data_is_all_zeros(self):
        solo = self.make_user("solo@example.com")
        organization = self.make_org("Solo", owner=solo)
        data = self.get_dashboard(solo, organization).data

        self.assertEqual(
            data["organization"],
            {"id": organization.pk, "name": "Solo", "members": 1, "teams": 0},
        )
        self.assertEqual(
            {k: data["projects"][k] for k in ("total", "active", "archived")},
            {"total": 0, "active": 0, "archived": 0},
        )
        self.assertEqual(data["projects"]["by_team"], [])
        tasks = data["tasks"]
        self.assertEqual((tasks["total"], tasks["open"], tasks["completed"]), (0, 0, 0))
        self.assertEqual(tasks["completion_rate"], 0.0)
        self.assertEqual(tasks["by_status"], [])
        self.assertEqual([p["count"] for p in tasks["open_by_priority"]], [0, 0, 0, 0])
        activity = data["activity"]
        self.assertEqual((activity["actions"], activity["active_users"]), (0, 0))
        self.assertEqual(activity["top_users"], [])
        self.assertTrue(all(day["actions"] == 0 for day in activity["daily"]))

    def test_organization_block(self):
        data = self.get_dashboard().data["organization"]
        self.assertEqual(data["name"], "Acme")
        self.assertEqual(data["members"], 7)
        self.assertEqual(data["teams"], 1)

    def test_projects_overview(self):
        design = self.make_team(self.org, "Design", owner=self.t_owner)
        self.make_team(self.org, "Empty team")
        self.make_project(design, "Logo")
        self.make_project(self.team, "Old site", status=Project.Status.ARCHIVED)

        projects = self.get_dashboard().data["projects"]
        self.assertEqual((projects["total"], projects["active"], projects["archived"]), (3, 2, 1))
        self.assertEqual(
            [(t["name"], t["projects"], t["active"]) for t in projects["by_team"]],
            [("Backend", 2, 1), ("Design", 1, 1), ("Empty team", 0, 0)],
        )

    # -- tasks -----------------------------------------------------------------------------

    def test_tasks_overview(self):
        today = timezone.localdate()
        self.make_task("open", assignee=self.t_member, priority=Task.Priority.HIGH)
        self.make_task("late", end_date=today - timedelta(days=1), priority=Task.Priority.URGENT)
        self.make_task("doing", column=self.doing, assignee=self.t_owner)
        self.make_task(
            "finished",
            column=self.done,
            completed_at=timezone.now(),
            end_date=today - timedelta(days=3),  # late, but finished: not overdue
        )

        tasks = self.get_dashboard().data["tasks"]
        self.assertEqual((tasks["total"], tasks["open"], tasks["completed"]), (4, 3, 1))
        self.assertEqual(tasks["completion_rate"], 25.0)
        self.assertEqual(tasks["overdue"], 1)
        self.assertEqual(tasks["unassigned"], 1)  # "late" (the finished one does not count)
        self.assertEqual(
            [(s["status"], s["is_done"], s["count"]) for s in tasks["by_status"]],
            [("In Progress", False, 1), ("To Do", False, 2), ("Done", True, 1)],
        )
        by_priority = {p["priority"]: p["count"] for p in tasks["open_by_priority"]}
        self.assertEqual(by_priority, {4: 1, 3: 1, 2: 1, 1: 0})
        self.assertEqual(
            [p["label"] for p in tasks["open_by_priority"]], ["Urgent", "High", "Medium", "Low"]
        )

    def test_the_period_limits_created_and_completed(self):
        old = timezone.now() - timedelta(days=100)
        task = self.make_task("old", column=self.done, completed_at=old)
        Task.objects.filter(pk=task.pk).update(created_at=old)
        self.make_task("new", column=self.done, completed_at=timezone.now())

        tasks = self.get_dashboard().data["tasks"]
        self.assertEqual((tasks["total"], tasks["completed"]), (2, 2))
        self.assertEqual((tasks["created_in_period"], tasks["completed_in_period"]), (1, 1))

        wide = self.get_dashboard(query="?days=365").data["tasks"]
        self.assertEqual((wide["created_in_period"], wide["completed_in_period"]), (2, 2))

    # -- activity of the users -------------------------------------------------------------

    def test_user_activity(self):
        for title in ("a", "b", "c"):
            self.as_user(self.t_member, lambda title=title: self.make_task(title))
        task = self.as_user(self.t_owner, lambda: self.make_task("d"))

        def rename():
            task.title = "d (renamed)"
            task.save()

        self.as_user(self.t_owner, rename)

        activity = self.get_dashboard().data["activity"]
        system = AuditLog.objects.filter(actor__isnull=True).count()  # the project of setUp
        self.assertEqual(activity["actions"], system + 5)
        self.assertEqual(activity["system_actions"], system)
        self.assertEqual(activity["active_users"], 2)

        busiest, second = activity["top_users"]
        self.assertEqual(
            (busiest["email"], busiest["actions"], busiest["created"], busiest["updated"]),
            (self.t_member.email, 3, 3, 0),
        )
        self.assertEqual(
            (second["email"], second["actions"], second["created"], second["updated"]),
            (self.t_owner.email, 2, 1, 1),
        )
        self.assertEqual(second["deleted"], 0)
        self.assertEqual(busiest["name"], self.t_member.email)  # no first / last name: the e-mail
        self.assertIsNotNone(busiest["last_activity"])

        # everything happened today
        self.assertEqual(activity["daily"][-1]["actions"], activity["actions"])
        self.assertEqual(sum(day["actions"] for day in activity["daily"]), activity["actions"])

    def test_limit_cuts_the_list_of_top_users(self):
        self.as_user(self.t_member, lambda: self.make_task("a"))
        self.as_user(self.t_owner, lambda: self.make_task("b"))
        users = self.get_dashboard(query="?limit=1").data["activity"]["top_users"]
        self.assertEqual(len(users), 1)

    def test_old_activity_is_outside_the_period(self):
        self.as_user(self.t_member, lambda: self.make_task("a"))
        AuditLog.objects.filter(actor=self.t_member).update(
            created_at=timezone.now() - timedelta(days=40)
        )

        recent = self.get_dashboard(query="?days=30").data["activity"]
        self.assertEqual((recent["active_users"], recent["top_users"]), (0, []))

        longer = self.get_dashboard(query="?days=60").data["activity"]
        self.assertEqual([u["email"] for u in longer["top_users"]], [self.t_member.email])

    # -- tenants ---------------------------------------------------------------------------

    def test_another_organization_never_leaks_in(self):
        beta = self.make_org("Beta")
        b_owner = self.make_user("owner@beta.com")
        self.add_member(beta, b_owner, Role.OWNER)
        team_b = self.make_team(beta, "Ops", owner=b_owner)
        project_b = self.make_project(team_b, "Beta site")
        self.as_user(b_owner, lambda: self.make_task("Beta task", project=project_b))

        acme = self.get_dashboard().data
        self.assertEqual(acme["projects"]["total"], 1)
        self.assertEqual(acme["tasks"]["total"], 0)
        self.assertEqual(acme["activity"]["active_users"], 0)
        self.assertEqual([t["name"] for t in acme["projects"]["by_team"]], ["Backend"])

        own = self.get_dashboard(b_owner, beta).data
        self.assertEqual((own["projects"]["total"], own["tasks"]["total"]), (1, 1))
        self.assertEqual([u["email"] for u in own["activity"]["top_users"]], [b_owner.email])

        # and nobody opens the dashboard of the other organization
        self.assertEqual(self.get_dashboard(b_owner, self.org).status_code, 404)
        self.assertEqual(self.get_dashboard(self.org_owner, beta).status_code, 404)

    # -- cost ------------------------------------------------------------------------------

    def count_queries(self):
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.get_dashboard().status_code, 200)
        return len(queries)

    def test_the_number_of_queries_does_not_depend_on_the_amount_of_data(self):
        before = self.count_queries()

        design = self.make_team(self.org, "Design", owner=self.t_owner)
        for index in range(3):
            project = self.make_project(design, f"Project {index}")
            for number in range(4):
                self.as_user(
                    self.t_member, lambda: self.make_task(f"Task {number}", project=project)
                )

        self.assertEqual(self.count_queries(), before)
