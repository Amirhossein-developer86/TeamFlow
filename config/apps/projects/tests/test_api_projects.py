from apps.projects.models import Column, Project

from .base import ProjectAPITestCase, TeamRole


class ProjectCreateTests(ProjectAPITestCase):
    def post(self, data, user=None, org=None):
        self.act_as(user)
        return self.call("post", self.projects_url(), org or self.org, data)

    def test_requires_authentication(self):
        self.assertEqual(self.post({"team": self.team.pk, "name": "X"}, None).status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_owner)
        response = self.client.post(self.projects_url(), {"team": self.team.pk, "name": "X"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_team_owner_creates_a_project_with_default_columns(self):
        response = self.post({"team": self.team.pk, "name": "Website", "description": "New site"}, self.t_owner)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["name"], "Website")
        self.assertEqual(response.data["status"], "active")
        self.assertEqual(response.data["team"], self.team.pk)
        self.assertEqual(response.data["team_name"], "Backend")
        self.assertEqual(response.data["columns_count"], 3)
        self.assertEqual(response.data["tasks_count"], 0)
        self.assertEqual(response.data["created_by"], self.t_owner.pk)
        project = Project.objects.get(pk=response.data["id"])
        self.assertEqual(project.organization, self.org)
        self.assertEqual(
            list(project.columns.values_list("name", "is_done")),
            [("To Do", False), ("In Progress", False), ("Done", True)],
        )

    def test_team_admin_can_create(self):
        self.assertEqual(self.post({"team": self.team.pk, "name": "A"}, self.t_admin).status_code, 201)

    def test_organization_admin_can_create_in_a_team_he_is_not_in(self):
        self.assertEqual(self.post({"team": self.team.pk, "name": "A"}, self.org_admin).status_code, 201)

    def test_member_and_viewer_cannot_create(self):
        for user in (self.t_member, self.t_viewer):
            response = self.post({"team": self.team.pk, "name": "Nope"}, user)
            self.assertEqual(response.status_code, 403, user.email)
        self.assertFalse(Project.objects.filter(name="Nope").exists())

    def test_user_outside_the_organization_is_denied(self):
        response = self.post({"team": self.team.pk, "name": "Nope"}, self.outsider)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Project.objects.exists())

    def test_team_is_required(self):
        response = self.post({"name": "X"}, self.t_owner)
        self.assertEqual(response.status_code, 400)
        self.assertIn("team", response.data)

    def test_team_the_user_cannot_see_is_like_a_missing_team(self):
        other_team = self.make_team(self.org, "Secret")
        for team_id in (other_team.pk, 999999):
            response = self.post({"team": team_id, "name": "X"}, self.t_owner)
            self.assertEqual(response.status_code, 400, team_id)
            self.assertIn("team", response.data)

    def test_name_is_required_and_not_blank(self):
        self.assertEqual(self.post({"team": self.team.pk}, self.t_owner).status_code, 400)
        self.assertEqual(self.post({"team": self.team.pk, "name": "   "}, self.t_owner).status_code, 400)

    def test_name_is_unique_in_the_team_ignoring_case(self):
        self.make_project(name="Website")
        response = self.post({"team": self.team.pk, "name": "website"}, self.t_owner)
        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.data)

    def test_same_name_in_another_team_is_fine(self):
        self.make_project(name="Website")
        other = self.make_team(self.org, "Frontend")
        response = self.post({"team": other.pk, "name": "Website"}, self.org_admin)
        self.assertEqual(response.status_code, 201, response.data)

    def test_dates(self):
        ok = self.post(
            {"team": self.team.pk, "name": "A", "start_date": "2026-01-01", "end_date": "2026-02-01"},
            self.t_owner,
        )
        self.assertEqual(ok.status_code, 201, ok.data)
        bad = self.post(
            {"team": self.team.pk, "name": "B", "start_date": "2026-03-01", "end_date": "2026-02-01"},
            self.t_owner,
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("end_date", bad.data)

    def test_organization_and_creator_cannot_be_chosen_in_the_body(self):
        other_org = self.make_org("Other")
        response = self.post(
            {
                "team": self.team.pk,
                "name": "A",
                "organization": other_org.pk,
                "created_by": self.t_member.pk,
                "status": "archived",
            },
            self.t_owner,
        )
        self.assertEqual(response.status_code, 201)
        project = Project.objects.get(pk=response.data["id"])
        self.assertEqual(project.organization, self.org)
        self.assertEqual(project.created_by, self.t_owner)
        self.assertEqual(project.status, "archived")  # status is a normal writable field


class ProjectListTests(ProjectAPITestCase):
    def setUp(self):
        super().setUp()
        self.web = self.make_project(name="Website")
        self.api = self.make_project(name="Api", status="archived")
        self.other_team = self.make_team(self.org, "Frontend", owner=self.t_owner)
        self.ui = self.make_project(self.other_team, "UI kit")
        self.hidden_team = self.make_team(self.org, "Secret")
        self.hidden = self.make_project(self.hidden_team, "Hidden")

    def names(self, response):
        return [p["name"] for p in response.data]

    def get(self, user, query=""):
        self.act_as(user)
        return self.call("get", self.projects_url() + query, self.org)

    def test_requires_authentication(self):
        self.assertEqual(self.get(None).status_code, 401)

    def test_team_member_sees_only_the_projects_of_his_teams(self):
        response = self.get(self.t_owner)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(self.names(response)), ["Api", "UI kit", "Website"])

    def test_viewer_sees_the_projects_of_his_team_only(self):
        self.assertEqual(sorted(self.names(self.get(self.t_viewer))), ["Api", "Website"])

    def test_plain_member_sees_nothing(self):
        self.assertEqual(self.get(self.plain).data, [])

    def test_organization_admin_sees_every_project_of_the_tenant(self):
        for user in (self.org_owner, self.org_admin):
            self.assertEqual(
                sorted(self.names(self.get(user))), ["Api", "Hidden", "UI kit", "Website"]
            )

    def test_counts(self):
        response = self.get(self.t_owner, "?q=website")
        self.assertEqual(response.data[0]["columns_count"], 3)
        self.assertEqual(response.data[0]["tasks_count"], 0)

    def test_filter_by_team(self):
        response = self.get(self.org_admin, f"?team={self.other_team.pk}")
        self.assertEqual(self.names(response), ["UI kit"])

    def test_filter_by_status(self):
        self.assertEqual(self.names(self.get(self.t_owner, "?status=archived")), ["Api"])
        self.assertEqual(self.get(self.t_owner, "?status=nonsense").status_code, 400)

    def test_search(self):
        self.assertEqual(self.names(self.get(self.t_owner, "?q=ui")), ["UI kit"])

    def test_ordering(self):
        self.assertEqual(self.names(self.get(self.t_owner, "?ordering=-name")), ["Website", "UI kit", "Api"])
        self.assertEqual(self.get(self.t_owner, "?ordering=password").status_code, 400)

    def test_bad_parameters_are_a_400_not_a_500(self):
        self.assertEqual(self.get(self.t_owner, "?team=abc").status_code, 400)
        self.assertEqual(self.get(self.t_owner, "?team=" + "9" * 30).status_code, 400)


class ProjectDetailTests(ProjectAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.make_project(name="Website")
        self.url = self.project_url(self.project.pk)

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 401)

    def test_every_team_role_can_read(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin):
            self.act_as(user)
            response = self.call("get", self.url, self.org)
            self.assertEqual(response.status_code, 200, user.email)
            self.assertEqual(response.data["name"], "Website")

    def test_a_user_who_is_not_in_the_team_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 404)

    def test_unknown_and_huge_ids_are_404(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("get", self.project_url(999999), self.org).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/projects/{'9' * 25}/", HTTP_X_ORGANIZATION=str(self.org.pk)).status_code, 404)

    def test_update_by_owner_and_admin(self):
        for user in (self.t_owner, self.t_admin, self.org_admin):
            self.act_as(user)
            response = self.call("patch", self.url, self.org, {"description": f"by {user.pk}"})
            self.assertEqual(response.status_code, 200, user.email)
            self.assertEqual(response.data["description"], f"by {user.pk}")

    def test_member_and_viewer_cannot_update(self):
        for user in (self.t_member, self.t_viewer):
            self.act_as(user)
            self.assertEqual(self.call("patch", self.url, self.org, {"name": "Hacked"}).status_code, 403, user.email)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Website")

    def test_user_without_access_cannot_update_and_does_not_learn_it_exists(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("patch", self.url, self.org, {"name": "Hacked"}).status_code, 404)

    def test_rename_must_stay_unique(self):
        self.make_project(name="Mobile")
        self.act_as(self.t_owner)
        self.assertEqual(self.call("patch", self.url, self.org, {"name": "mobile"}).status_code, 400)
        self.assertEqual(self.call("patch", self.url, self.org, {"name": "WEBSITE"}).status_code, 200)

    def test_archive(self):
        self.act_as(self.t_admin)
        response = self.call("patch", self.url, self.org, {"status": "archived"})
        self.assertEqual(response.data["status"], "archived")

    def test_project_cannot_move_to_another_team(self):
        other = self.make_team(self.org, "Frontend", owner=self.t_owner)
        self.act_as(self.t_owner)
        response = self.call("patch", self.url, self.org, {"team": other.pk})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.call("patch", self.url, self.org, {"team": self.team.pk}).status_code, 200)

    def test_dates_are_validated_against_the_stored_ones(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("patch", self.url, self.org, {"start_date": "2026-05-01"}).status_code, 200)
        self.assertEqual(self.call("patch", self.url, self.org, {"end_date": "2026-04-01"}).status_code, 400)

    def test_put_is_not_allowed(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("put", self.url, self.org, {"name": "X"}).status_code, 405)

    def test_only_the_team_owner_can_delete(self):
        for user in (self.t_admin, self.t_member, self.t_viewer):
            self.act_as(user)
            self.assertEqual(self.call("delete", self.url, self.org).status_code, 403, user.email)
        self.assertTrue(Project.objects.filter(pk=self.project.pk).exists())
        self.act_as(self.t_owner)
        self.assertEqual(self.call("delete", self.url, self.org).status_code, 204)
        self.assertFalse(Project.objects.filter(pk=self.project.pk).exists())
        self.assertFalse(Column.objects.filter(project_id=self.project.pk).exists())

    def test_deleting_a_project_deletes_its_columns_and_tasks(self):
        from apps.tasks.models import Task

        Task.objects.create(
            organization=self.org, project=self.project, column=self.col(self.project, "To Do"), title="T"
        )
        self.act_as(self.org_owner)
        self.assertEqual(self.call("delete", self.url, self.org).status_code, 204)
        self.assertFalse(Task.objects.exists())

    def test_effective_team_roles_come_from_the_policy_table(self):
        # An organization admin acts as owner of every team.
        self.act_as(self.org_admin)
        self.assertEqual(self.call("delete", self.url, self.org).status_code, 204)


class ProjectQueryParamsTests(ProjectAPITestCase):
    """Filters (django-filter), search, ordering and pagination of the project list."""

    def setUp(self):
        super().setUp()
        self.other_team = self.make_team(self.org, "Frontend", owner=self.t_owner)
        self.alpha = self.make_project(name="Alpha")
        self.beta = self.make_project(name="Beta", status=Project.Status.ARCHIVED)
        self.gamma = self.make_project(self.other_team, name="Gamma", description="mobile app")
        self.delta = self.make_project(name="Delta")

    def get(self, query="", url=None):
        self.act_as(self.org_admin)
        return self.call("get", (url or self.projects_url()) + query, self.org)

    def names(self, query=""):
        return [project["name"] for project in self.get(query).data]

    def test_ordered_by_name_by_default(self):
        self.assertEqual(self.names(), ["Alpha", "Beta", "Delta", "Gamma"])

    def test_ordering(self):
        self.assertEqual(self.names("?ordering=-name"), ["Gamma", "Delta", "Beta", "Alpha"])
        self.assertEqual(self.get("?ordering=secret").status_code, 400)

    def test_filter_by_team_and_status(self):
        self.assertEqual(self.names(f"?team={self.other_team.pk}"), ["Gamma"])
        self.assertEqual(self.names("?status=archived"), ["Beta"])
        self.assertEqual(self.names(f"?team={self.team.pk}&status=active"), ["Alpha", "Delta"])

    def test_a_wrong_filter_names_the_parameter(self):
        for query, name in (("?status=done", "status"), ("?team=abc", "team"), ("?team=-1", "team")):
            response = self.get(query)
            self.assertEqual(response.status_code, 400, query)
            self.assertIn(name, response.data, query)

    def test_search_in_the_name_and_the_description(self):
        self.assertEqual(self.names("?q=alp"), ["Alpha"])
        self.assertEqual(self.names("?q=mobile"), ["Gamma"])

    def test_pagination(self):
        self.assertIsInstance(self.get().data, list)
        page = self.get("?limit=3").data
        self.assertEqual((page["count"], len(page["results"])), (4, 3))
        second = self.get("?limit=3&offset=3").data
        self.assertEqual([p["name"] for p in second["results"]], ["Gamma"])

    def test_the_columns_are_paginated_too(self):
        url = self.columns_url(self.alpha.pk)
        self.assertEqual(len(self.get(url=url).data), 3)
        page = self.get("?limit=2", url=url).data
        self.assertEqual((page["count"], [c["name"] for c in page["results"]]), (3, ["To Do", "In Progress"]))

    def test_the_board_is_not_paginated(self):
        data = self.get("?limit=1", url=self.board_url(self.alpha.pk)).data
        self.assertEqual(len(data["columns"]), 3)

    def test_the_list_parameters_do_not_touch_one_project(self):
        response = self.get("?status=archived&q=zzz&limit=1", url=self.project_url(self.alpha.pk))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "Alpha")
