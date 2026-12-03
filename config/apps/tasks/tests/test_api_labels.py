from apps.tasks.models import Label

from .base import TaskAPITestCase


class LabelTests(TaskAPITestCase):
    def post(self, data, user):
        self.act_as(user)
        return self.call("post", self.labels_url(), self.org, data)

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.labels_url(), self.org).status_code, 401)

    def test_writers_create_labels(self):
        for user, name in ((self.t_owner, "a"), (self.t_admin, "b"), (self.t_member, "c")):
            response = self.post({"project": self.project.pk, "name": name, "color": "#00ff00"}, user)
            self.assertEqual(response.status_code, 201, response.data)
        label = Label.objects.get(name="a")
        self.assertEqual(label.organization, self.org)
        self.assertEqual(label.project, self.project)

    def test_default_color(self):
        response = self.post({"project": self.project.pk, "name": "plain"}, self.t_member)
        self.assertEqual(response.data["color"], "#808080")

    def test_viewer_cannot_create(self):
        self.assertEqual(self.post({"project": self.project.pk, "name": "x"}, self.t_viewer).status_code, 403)

    def test_user_who_cannot_see_the_project_gets_400(self):
        response = self.post({"project": self.project.pk, "name": "x"}, self.plain)
        self.assertEqual(response.status_code, 400)
        self.assertIn("project", response.data)

    def test_validation(self):
        for body in (
            {"project": self.project.pk},
            {"project": self.project.pk, "name": " "},
            {"name": "x"},
            {"project": self.project.pk, "name": "x", "color": "red"},
            {"project": self.project.pk, "name": "x", "color": "#12345"},
            {"project": self.project.pk, "name": "x", "color": "#12345g"},
        ):
            self.assertEqual(self.post(body, self.t_member).status_code, 400, body)

    def test_name_is_unique_per_project_ignoring_case(self):
        self.make_label("bug")
        self.assertEqual(self.post({"project": self.project.pk, "name": "BUG"}, self.t_member).status_code, 400)
        other = self.make_project(name="Mobile")
        self.assertEqual(self.post({"project": other.pk, "name": "bug"}, self.t_member).status_code, 201)

    def test_list_is_limited_to_visible_projects_and_filterable(self):
        mine = self.make_label("bug")
        other_team = self.make_team(self.org, "Frontend", owner=self.t_owner)
        elsewhere = self.make_project(other_team, "UI")
        self.make_label("ui", project=elsewhere)
        hidden_team = self.make_team(self.org, "Secret")
        self.make_label("hidden", project=self.make_project(hidden_team, "X"))

        self.act_as(self.t_member)
        self.assertEqual([l["name"] for l in self.call("get", self.labels_url(), self.org).data], ["bug"])
        self.act_as(self.t_owner)
        self.assertEqual(sorted(l["name"] for l in self.call("get", self.labels_url(), self.org).data), ["bug", "ui"])
        response = self.call("get", self.labels_url() + f"?project={self.project.pk}", self.org)
        self.assertEqual([l["id"] for l in response.data], [mine.pk])
        self.assertEqual(self.call("get", self.labels_url() + "?project=abc", self.org).status_code, 400)
        self.act_as(self.org_admin)
        self.assertEqual(len(self.call("get", self.labels_url(), self.org).data), 3)

    def test_search(self):
        self.make_label("backend")
        self.make_label("bug")
        self.act_as(self.t_member)
        self.assertEqual([l["name"] for l in self.call("get", self.labels_url() + "?q=back", self.org).data], ["backend"])

    def test_update(self):
        label = self.make_label("bug")
        self.act_as(self.t_member)
        response = self.call("patch", self.label_url(label.pk), self.org, {"name": "defect", "color": "#0000ff"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data["name"], response.data["color"]), ("defect", "#0000ff"))
        self.make_label("other")
        self.assertEqual(self.call("patch", self.label_url(label.pk), self.org, {"name": "OTHER"}).status_code, 400)
        self.assertEqual(self.call("patch", self.label_url(label.pk), self.org, {"name": "DEFECT"}).status_code, 200)

    def test_label_cannot_change_project(self):
        label = self.make_label("bug")
        other = self.make_project(name="Mobile")
        self.act_as(self.t_member)
        self.assertEqual(self.call("patch", self.label_url(label.pk), self.org, {"project": other.pk}).status_code, 400)

    def test_viewer_cannot_update_or_delete(self):
        label = self.make_label("bug")
        self.act_as(self.t_viewer)
        self.assertEqual(self.call("get", self.label_url(label.pk), self.org).status_code, 200)
        self.assertEqual(self.call("patch", self.label_url(label.pk), self.org, {"name": "x"}).status_code, 403)
        self.assertEqual(self.call("delete", self.label_url(label.pk), self.org).status_code, 403)

    def test_user_outside_the_team_gets_404(self):
        label = self.make_label("bug")
        self.act_as(self.plain)
        for method in ("get", "patch", "delete"):
            self.assertEqual(self.call(method, self.label_url(label.pk), self.org, {"name": "x"}).status_code, 404, method)

    def test_deleting_a_label_removes_it_from_the_tasks_only(self):
        label = self.make_label("bug")
        task = self.make_task("T")
        task.labels.add(label)
        self.act_as(self.t_member)
        self.assertEqual(self.call("delete", self.label_url(label.pk), self.org).status_code, 204)
        task.refresh_from_db()
        self.assertEqual(task.labels.count(), 0)
        self.assertEqual(task.title, "T")

    def test_put_is_not_allowed(self):
        label = self.make_label("bug")
        self.act_as(self.t_owner)
        self.assertEqual(self.call("put", self.label_url(label.pk), self.org, {"name": "x"}).status_code, 405)
