import datetime
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext

from .base import TaskAPITestCase


class TaskListTests(TaskAPITestCase):
    def setUp(self):
        super().setUp()
        self.bug = self.make_label("bug")
        self.feature = self.make_label("feature")
        self.t1 = self.make_task("Fix login bug", priority=4, assignee=self.t_member,
                                 start_date=datetime.date(2026, 6, 1), end_date=datetime.date(2026, 6, 10),
                                 description="500 on empty password")
        self.t1.labels.add(self.bug)
        self.t2 = self.make_task("Dark mode", column=self.doing, priority=1, assignee=self.t_admin,
                                 end_date=datetime.date(2026, 7, 1))
        self.t2.labels.add(self.feature)
        self.t3 = self.make_task("Write docs", column=self.done, priority=2)
        self.sub = self.make_task("Check password rules", parent=self.t1)

    def get(self, query="", user=None):
        self.act_as(user or self.t_member)
        return self.call("get", self.tasks_url() + query, self.org)

    def titles_of(self, response):
        return [t["title"] for t in response.data]

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.tasks_url(), self.org).status_code, 401)

    def test_team_members_see_every_task_of_their_projects_newest_first(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.titles_of(response), ["Check password rules", "Write docs", "Dark mode", "Fix login bug"])

    def test_fields_of_the_list_items(self):
        item = [t for t in self.get().data if t["id"] == self.t1.pk][0]
        self.assertEqual(item["project"], self.project.pk)
        self.assertEqual(item["priority"], 4)
        self.assertEqual(item["assignee_detail"]["email"], self.t_member.email)
        self.assertEqual([l["name"] for l in item["labels_detail"]], ["bug"])
        self.assertEqual(item["subtasks_count"], 1)
        self.assertNotIn("subtasks", item)  # only the detail endpoint lists them

    def test_user_who_is_in_no_team_sees_nothing(self):
        self.assertEqual(self.get(user=self.plain).data, [])

    def test_organization_admin_sees_everything_in_the_tenant(self):
        other_team = self.make_team(self.org, "Secret")
        self.make_task("Hidden", project=self.make_project(other_team, "X"))
        self.assertIn("Hidden", self.titles_of(self.get(user=self.org_admin)))
        self.assertNotIn("Hidden", self.titles_of(self.get(user=self.t_owner)))

    def test_filter_by_project_and_column(self):
        other = self.make_project(name="Mobile")
        self.make_task("Other", project=other)
        self.assertNotIn("Other", self.titles_of(self.get(f"?project={self.project.pk}")))
        self.assertEqual(self.titles_of(self.get(f"?project={other.pk}")), ["Other"])
        self.assertEqual(self.titles_of(self.get(f"?column={self.doing.pk}")), ["Dark mode"])

    def test_filter_by_assignee(self):
        self.assertEqual(self.titles_of(self.get(f"?assignee={self.t_admin.pk}")), ["Dark mode"])
        self.assertEqual(self.titles_of(self.get("?assignee=me", user=self.t_member)), ["Fix login bug"])
        self.assertEqual(self.titles_of(self.get("?assignee=none")), ["Check password rules", "Write docs"])

    def test_filter_by_priority(self):
        self.assertEqual(self.titles_of(self.get("?priority=4")), ["Fix login bug"])
        self.assertEqual(self.get("?priority=9").status_code, 400)
        self.assertEqual(self.get("?priority=high").status_code, 400)

    def test_filter_by_label(self):
        self.assertEqual(self.titles_of(self.get(f"?label={self.bug.pk}")), ["Fix login bug"])

    def test_filter_by_parent(self):
        self.assertEqual(self.titles_of(self.get(f"?parent={self.t1.pk}")), ["Check password rules"])
        self.assertEqual(len(self.get("?parent=none").data), 3)

    def test_filter_by_completed(self):
        from apps.tasks.services import move_task

        move_task(self.t3, self.done)
        self.assertEqual(self.titles_of(self.get("?completed=true")), ["Write docs"])
        self.assertEqual(len(self.get("?completed=false").data), 3)
        self.assertEqual(self.get("?completed=maybe").status_code, 400)

    def test_filter_by_dates(self):
        self.assertEqual(self.titles_of(self.get("?end_date_before=2026-06-30")), ["Fix login bug"])
        self.assertEqual(self.titles_of(self.get("?end_date_after=2026-06-30")), ["Dark mode"])
        self.assertEqual(self.titles_of(self.get("?start_date_after=2026-05-01")), ["Fix login bug"])
        self.assertEqual(self.get("?end_date_before=31-12-2026").status_code, 400)
        self.assertEqual(self.get("?end_date_before=2026-13-45").status_code, 400)

    def test_search_in_title_and_description(self):
        self.assertEqual(sorted(self.titles_of(self.get("?q=password"))), ["Check password rules", "Fix login bug"])
        self.assertEqual(self.titles_of(self.get("?q=DARK")), ["Dark mode"])

    def test_filters_combine(self):
        self.assertEqual(self.titles_of(self.get(f"?project={self.project.pk}&priority=4&assignee=me")), ["Fix login bug"])
        self.assertEqual(self.get(f"?priority=1&label={self.bug.pk}").data, [])

    def test_ordering(self):
        self.assertEqual(self.titles_of(self.get("?ordering=-priority&parent=none")), ["Fix login bug", "Write docs", "Dark mode"])
        self.assertEqual(self.titles_of(self.get("?ordering=title&parent=none")), ["Dark mode", "Fix login bug", "Write docs"])
        self.assertEqual(self.titles_of(self.get("?ordering=-end_date&parent=none")), ["Dark mode", "Fix login bug", "Write docs"])
        self.assertEqual(self.titles_of(self.get("?ordering=end_date&parent=none")), ["Fix login bug", "Dark mode", "Write docs"])  # no end date: last
        self.assertEqual(self.get("?ordering=secret").status_code, 400)

    def test_bad_ids_are_a_400_not_a_500(self):
        for query in ("?project=abc", "?column=-1", "?label=" + "9" * 30, "?assignee=abc", "?parent=abc"):
            self.assertEqual(self.get(query).status_code, 400, query)

    def test_number_of_queries_does_not_depend_on_the_number_of_tasks(self):
        self.act_as(self.t_member)
        with CaptureQueriesContext(connection) as small:
            self.call("get", self.tasks_url(), self.org)
        for i in range(20):
            task = self.make_task(f"Extra {i}", assignee=self.t_member)
            task.labels.add(self.bug, self.feature)
            self.make_task(f"Sub {i}", parent=task)
        with CaptureQueriesContext(connection) as big:
            response = self.call("get", self.tasks_url(), self.org)
        self.assertEqual(len(response.data), 4 + 40)
        self.assertEqual(len(small), len(big))

    def test_detail_queries_do_not_depend_on_the_number_of_subtasks(self):
        self.act_as(self.t_member)
        with CaptureQueriesContext(connection) as small:
            self.call("get", self.task_url(self.t1.pk), self.org)
        for i in range(15):
            sub = self.make_task(f"S{i}", parent=self.t1, assignee=self.t_admin, position=i + 1)
            sub.labels.add(self.bug)
        with CaptureQueriesContext(connection) as big:
            response = self.call("get", self.task_url(self.t1.pk), self.org)
        self.assertEqual(len(response.data["subtasks"]), 16)
        self.assertEqual(len(small), len(big))


class TaskPaginationTests(TaskAPITestCase):
    """?limit=&offset= (without ?limit= the list is a plain array)."""

    def setUp(self):
        super().setUp()
        for index in range(22):
            self.make_task(f"Card {index:02d}")
        for index in range(3):
            self.make_task(f"Urgent {index}", priority=4)

    def get(self, query="", url=None, user=None):
        self.act_as(user or self.t_member)
        return self.call("get", (url or self.tasks_url()) + query, self.org)

    def test_without_a_limit_the_list_is_a_plain_array(self):
        data = self.get().data
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 25)

    def test_with_a_limit_the_list_is_a_page(self):
        data = self.get("?limit=10").data
        self.assertEqual(set(data), {"count", "next", "previous", "results"})
        self.assertEqual((data["count"], len(data["results"])), (25, 10))
        self.assertIsNotNone(data["next"])
        self.assertIsNone(data["previous"])

    def test_the_pages_do_not_overlap_and_cover_everything(self):
        seen = []
        for offset in (0, 10, 20):
            page = self.get(f"?limit=10&offset={offset}").data
            seen += [task["id"] for task in page["results"]]
        self.assertEqual(len(seen), 25)
        self.assertEqual(len(set(seen)), 25)
        last = self.get("?limit=10&offset=20").data
        self.assertEqual(len(last["results"]), 5)
        self.assertIsNone(last["next"])
        self.assertIsNotNone(last["previous"])

    def test_the_page_follows_the_ordering(self):
        data = self.get("?ordering=title&limit=3&offset=2").data
        self.assertEqual([task["title"] for task in data["results"]], ["Card 02", "Card 03", "Card 04"])

    def test_the_filters_are_applied_before_the_paging(self):
        data = self.get("?priority=4&limit=2").data
        self.assertEqual((data["count"], len(data["results"])), (3, 2))

    def test_the_limit_is_capped(self):
        from apps.projects.filters import OptionalLimitOffsetPagination

        self.assertEqual(OptionalLimitOffsetPagination.max_limit, 100)
        with mock.patch.object(OptionalLimitOffsetPagination, "max_limit", 5):
            self.assertEqual(len(self.get("?limit=1000").data["results"]), 5)

    def test_a_wrong_limit_is_ignored(self):
        for query in ("?limit=abc", "?limit=0", "?limit=-3", "?limit="):
            self.assertIsInstance(self.get(query).data, list, query)

    def test_an_offset_without_a_limit_is_ignored(self):
        self.assertEqual(len(self.get("?offset=20").data), 25)

    def test_the_labels_are_paginated_too(self):
        for index in range(5):
            self.make_label(f"label{index}")
        self.assertIsInstance(self.get(url=self.labels_url()).data, list)
        page = self.get("?limit=2", url=self.labels_url()).data
        self.assertEqual((page["count"], len(page["results"])), (5, 2))

    def test_the_subtasks_are_paginated_too(self):
        parent = self.make_task("Parent")
        for index in range(4):
            self.make_task(f"Sub {index}", parent=parent)
        url = self.subtasks_url(parent.pk)
        self.assertEqual(len(self.get(url=url).data), 4)
        page = self.get("?limit=3", url=url).data
        self.assertEqual((page["count"], len(page["results"])), (4, 3))


class ListQueryParamsTests(TaskAPITestCase):
    """Filtering, search and ordering come from DRF backends; the detail endpoints ignore them."""

    def setUp(self):
        super().setUp()
        self.bug = self.make_label("bug")
        self.docs = self.make_label("docs")
        self.make_label("backend")
        self.task = self.make_task("Fix login")

    def get(self, url, query=""):
        self.act_as(self.t_member)
        return self.call("get", url + query, self.org)

    def test_a_wrong_filter_names_the_parameter(self):
        for query, name in (("?priority=9", "priority"), ("?completed=maybe", "completed"),
                            ("?end_date_before=31-12-2026", "end_date_before"), ("?project=abc", "project"),
                            ("?assignee=x", "assignee"), ("?parent=x", "parent")):
            response = self.get(self.tasks_url(), query)
            self.assertEqual(response.status_code, 400, query)
            self.assertIn(name, response.data, query)

    def test_unknown_parameters_are_ignored(self):
        self.assertEqual(self.get(self.tasks_url(), "?whatever=1").status_code, 200)

    def test_search_in_the_labels(self):
        names = [label["name"] for label in self.get(self.labels_url(), "?q=b").data]
        self.assertEqual(sorted(names), ["backend", "bug"])

    def test_ordering_of_the_labels(self):
        names = [label["name"] for label in self.get(self.labels_url(), "?ordering=-name").data]
        self.assertEqual(names, ["docs", "bug", "backend"])
        self.assertEqual(self.get(self.labels_url(), "?ordering=color").status_code, 400)

    def test_the_default_order_of_the_labels(self):
        names = [label["name"] for label in self.get(self.labels_url()).data]
        self.assertEqual(names, ["backend", "bug", "docs"])

    def test_the_list_parameters_do_not_touch_one_task(self):
        response = self.get(self.task_url(self.task.pk), "?project=99999&q=nothing&ordering=secret&limit=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.task.pk)

    def test_the_same_user_limit_applies_to_the_tenant_endpoints(self):
        from django.core.cache import cache
        from rest_framework.throttling import SimpleRateThrottle

        cache.clear()
        self.addCleanup(cache.clear)
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {"user": "3/min"}):
            codes = [self.get(self.tasks_url()).status_code for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])
