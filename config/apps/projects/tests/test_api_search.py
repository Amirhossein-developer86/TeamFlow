from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.throttling import SimpleRateThrottle

from apps.comments.models import Comment
from apps.comments.tests.base import CommentAPITestCase
from apps.projects.models import Project
from apps.projects.search import (
    MARK_START,
    MARK_STOP,
    comment_vector,
    project_vector,
    search_query,
    task_vector,
)
from apps.tasks.models import Task


class SearchAPITestCase(CommentAPITestCase):
    """
    Team "Backend" (visible to its members) has the project "Website" (no text), the project
    "Payments" and three tasks / two comments; team "Secret" (nobody but the owners/admins
    of the organization) has a project, a task and a comment about "login" too.
    """

    def setUp(self):
        super().setUp()  # org Acme, team Backend, project Website, task "Fix login" (comment helpers)
        self.task.delete()  # start with a clean, known set of tasks

        self.payments = self.make_project(name="Payments", description="Stripe checkout and login flow")
        self.bug = self.make_task("Fix login bug", description="Users cannot reset password", priority=4)
        self.dark = self.make_task("Dark mode", description="Add a login screen theme")
        self.docs = self.make_task("Write docs")
        self.bug_comment = self.make_comment("The login redirect loops forever", task=self.bug)
        self.docs_comment = self.make_comment("Docs look fine", task=self.docs)

        self.secret_team = self.make_team(self.org, "Secret")
        self.vault = self.make_project(self.secret_team, "Vault", description="Hidden notes")
        self.secret_task = self.make_task("Secret login plan", project=self.vault)
        self.secret_comment = self.make_comment("hidden login note", task=self.secret_task, author=self.org_admin)

    @staticmethod
    def search_url():
        return reverse("search:search")

    def search(self, user, query="", org=None):
        self.act_as(user)
        return self.call("get", self.search_url() + query, org or self.org)

    @staticmethod
    def ids(section):
        return [hit["id"] for hit in section["results"]]


class SearchAccessTests(SearchAPITestCase):
    def test_requires_authentication(self):
        self.assertEqual(self.search(None, "?q=login").status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.client.get(self.search_url() + "?q=login").status_code, 403)

    def test_an_outsider_of_the_organization_is_refused(self):
        self.assertEqual(self.search(self.outsider, "?q=login").status_code, 403)

    def test_a_user_cannot_search_a_tenant_he_does_not_belong_to(self):
        self.make_other_company()
        self.assertEqual(self.search(self.t_owner, "?q=beta", org=self.org_b).status_code, 403)

    def test_only_get_is_allowed(self):
        self.act_as(self.t_owner)
        response = self.call("post", self.search_url(), self.org, {"q": "login"})
        self.assertEqual(response.status_code, 405)


class SearchResultsTests(SearchAPITestCase):
    def test_finds_projects_tasks_and_comments(self):
        data = self.search(self.t_owner, "?q=login").data
        self.assertEqual(data["query"], "login")
        self.assertEqual(self.ids(data["projects"]), [self.payments.pk])
        self.assertEqual(sorted(self.ids(data["tasks"])), sorted([self.bug.pk, self.dark.pk]))
        self.assertEqual(self.ids(data["comments"]), [self.bug_comment.pk])
        self.assertEqual([data[k]["count"] for k in ("projects", "tasks", "comments")], [1, 2, 1])

    def test_the_hits_describe_where_they_are(self):
        data = self.search(self.t_owner, "?q=login").data
        task = next(hit for hit in data["tasks"]["results"] if hit["id"] == self.bug.pk)
        self.assertEqual(task["title"], "Fix login bug")
        self.assertEqual((task["project"], task["project_name"]), (self.project.pk, "Website"))
        self.assertEqual((task["column"], task["column_name"]), (self.todo.pk, "To Do"))
        self.assertEqual(task["priority"], 4)
        self.assertIsNone(task["assignee"])
        self.assertIsNone(task["parent"])
        self.assertGreater(task["rank"], 0)

        comment = data["comments"]["results"][0]
        self.assertEqual((comment["task"], comment["task_title"]), (self.bug.pk, "Fix login bug"))
        self.assertEqual((comment["project"], comment["project_name"]), (self.project.pk, "Website"))
        self.assertEqual(comment["author"]["email"], "t-member@acme.com")

        project = data["projects"]["results"][0]
        self.assertEqual((project["name"], project["team"], project["team_name"]), ("Payments", self.team.pk, "Backend"))
        self.assertEqual(project["status"], "active")

    def test_every_word_must_match_the_beginning_of_a_word(self):
        data = self.search(self.t_owner, "?q=log bu&type=tasks").data
        self.assertEqual(self.ids(data["tasks"]), [self.bug.pk])  # "login bug"
        self.assertEqual(self.search(self.t_owner, "?q=log zzz&type=tasks").data["tasks"]["count"], 0)

    def test_a_word_in_the_title_ranks_above_a_word_in_the_description(self):
        data = self.search(self.t_owner, "?q=login&type=tasks").data
        self.assertEqual(self.ids(data["tasks"]), [self.bug.pk, self.dark.pk])  # title (A) before description (B)
        first, second = data["tasks"]["results"]
        self.assertGreater(first["rank"], second["rank"])

    def test_headlines_mark_the_matches_with_plain_text_markers(self):
        data = self.search(self.t_owner, "?q=login&type=tasks").data
        bug, dark = data["tasks"]["results"]
        self.assertEqual(bug["title_headline"], f"Fix {MARK_START}login{MARK_STOP} bug")
        self.assertIsNone(bug["description_headline"])  # the description has no match
        self.assertIn(f"{MARK_START}login{MARK_STOP}", dark["description_headline"])

        comment = self.search(self.t_owner, "?q=redirect&type=comments").data["comments"]["results"][0]
        self.assertIn(f"{MARK_START}redirect{MARK_STOP}", comment["body_headline"])

    def test_the_text_is_returned_as_it_is_only_our_markers_are_added(self):
        self.make_task("R&D login page")
        hit = self.search(self.t_owner, "?q=login&type=tasks").data["tasks"]["results"][0]
        self.assertIn("R&D", hit["title_headline"])  # not "R&amp;D": escaping is the job of the frontend
        self.assertIn(f"{MARK_START}login{MARK_STOP}", hit["title_headline"])
        self.assertNotIn("<mark>", hit["title_headline"])

    def test_a_new_row_is_searchable_at_once_and_a_changed_one_follows(self):
        self.assertEqual(self.search(self.t_owner, "?q=zebra&type=tasks").data["tasks"]["count"], 0)
        task = self.make_task("Zebra crossing")
        self.assertEqual(self.ids(self.search(self.t_owner, "?q=zebra&type=tasks").data["tasks"]), [task.pk])
        Task.objects.filter(pk=task.pk).update(title="Giraffe")
        self.assertEqual(self.search(self.t_owner, "?q=zebra&type=tasks").data["tasks"]["count"], 0)

    def test_text_without_a_word_finds_nothing_but_is_not_an_error(self):
        response = self.search(self.t_owner, "?q=!!")
        self.assertEqual(response.status_code, 200)
        for key in ("projects", "tasks", "comments"):
            self.assertEqual(response.data[key], {"count": 0, "results": []})

    def test_an_sql_looking_text_is_just_text(self):
        response = self.search(self.t_owner, "?q=x'); DROP TABLE tasks_task; --")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Task.objects.exists())

    def test_persian_text(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_tsvector('simple', %s)::text", ["خطا"])
            if not cursor.fetchone()[0]:
                self.skipTest("this database cannot split Persian words (C locale / non UTF-8)")
        task = self.make_task("رفع خطای ورود", description="کاربر نمی‌تواند وارد شود")
        data = self.search(self.t_owner, "?q=خطا&type=tasks").data
        self.assertEqual(self.ids(data["tasks"]), [task.pk])  # a prefix of "خطای"
        self.assertIn(f"{MARK_START}خطای{MARK_STOP}", data["tasks"]["results"][0]["title_headline"])


class SearchTypeAndPaginationTests(SearchAPITestCase):
    def test_type_limits_the_search_to_some_types(self):
        data = self.search(self.t_owner, "?q=login&type=tasks").data
        self.assertEqual(set(data), {"query", "tasks"})
        data = self.search(self.t_owner, "?q=login&type=comments,projects").data
        self.assertEqual(set(data), {"query", "projects", "comments"})

    def test_an_unknown_type_is_a_400_that_names_the_parameter(self):
        for query in ("?q=login&type=users", "?q=login&type=tasks,teams", "?q=login&type=,"):
            response = self.search(self.t_owner, query)
            self.assertEqual(response.status_code, 400, query)
            self.assertIn("type", response.data, query)

    def test_limit_and_offset_apply_to_every_type(self):
        for number in range(5):
            self.make_task(f"Report {number}")
        pages = [self.search(self.t_owner, f"?q=report&type=tasks&limit=2&offset={offset}").data["tasks"] for offset in (0, 2, 4)]
        self.assertEqual([page["count"] for page in pages], [5, 5, 5])
        self.assertEqual([len(page["results"]) for page in pages], [2, 2, 1])
        seen = [pk for page in pages for pk in self.ids(page)]
        self.assertEqual(len(set(seen)), 5)  # no hit twice, none lost

    def test_the_default_limit_is_ten(self):
        for number in range(12):
            self.make_task(f"Report {number}")
        section = self.search(self.t_owner, "?q=report&type=tasks").data["tasks"]
        self.assertEqual((section["count"], len(section["results"])), (12, 10))


class SearchValidationTests(SearchAPITestCase):
    def test_wrong_parameters_are_a_400_that_names_the_parameter(self):
        cases = (
            ("", "q"),  # missing
            ("?q=", "q"),
            ("?q=a", "q"),  # too short
            ("?q=" + "x" * 201, "q"),
            ("?q=login&limit=0", "limit"),
            ("?q=login&limit=51", "limit"),
            ("?q=login&limit=abc", "limit"),
            ("?q=login&offset=-1", "offset"),
            ("?q=login&offset=abc", "offset"),
        )
        for query, name in cases:
            response = self.search(self.t_owner, query)
            self.assertEqual(response.status_code, 400, query)
            self.assertIn(name, response.data, query)


class SearchVisibilityTests(SearchAPITestCase):
    """Exactly what the list endpoints show: the teams of the user, or everything for the organization admins."""

    def test_a_team_member_never_sees_another_teams_data(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer):
            data = self.search(user, "?q=login").data
            self.assertNotIn(self.secret_task.pk, self.ids(data["tasks"]), user.email)
            self.assertNotIn(self.secret_comment.pk, self.ids(data["comments"]), user.email)
            self.assertEqual(self.search(user, "?q=vault").data["projects"]["count"], 0, user.email)

    def test_the_viewer_can_search(self):
        data = self.search(self.t_viewer, "?q=login").data
        self.assertEqual(data["tasks"]["count"], 2)

    def test_organization_owners_and_admins_see_every_team(self):
        for user in (self.org_owner, self.org_admin):
            data = self.search(user, "?q=login").data
            self.assertIn(self.secret_task.pk, self.ids(data["tasks"]), user.email)
            self.assertIn(self.secret_comment.pk, self.ids(data["comments"]), user.email)
            self.assertEqual(data["tasks"]["count"], 3, user.email)
            self.assertEqual(self.search(user, "?q=vault").data["projects"]["count"], 1, user.email)

    def test_a_member_who_is_in_no_team_finds_nothing(self):
        response = self.search(self.plain, "?q=login")
        self.assertEqual(response.status_code, 200)
        for key in ("projects", "tasks", "comments"):
            self.assertEqual(response.data[key]["count"], 0)

    def test_a_removed_team_membership_removes_the_access_at_once(self):
        self.m_member.delete()
        self.assertEqual(self.search(self.t_member, "?q=login").data["tasks"]["count"], 0)

    def test_another_tenant_is_never_searched(self):
        self.make_other_company()
        for user in (self.org_owner, self.t_owner):
            data = self.search(user, "?q=beta").data
            self.assertEqual([data[k]["count"] for k in ("projects", "tasks", "comments")], [0, 0, 0], user.email)
        data = self.search(self.b_owner, "?q=beta", org=self.org_b).data
        self.assertEqual([data[k]["count"] for k in ("projects", "tasks", "comments")], [1, 1, 1])
        # ... and the data of Acme is not in Beta either
        data = self.search(self.b_owner, "?q=login", org=self.org_b).data
        self.assertEqual([data[k]["count"] for k in ("projects", "tasks", "comments")], [0, 0, 0])


class SearchPerformanceTests(SearchAPITestCase):
    def test_the_number_of_queries_does_not_grow_with_the_number_of_hits(self):
        def queries():
            with CaptureQueriesContext(connection) as context:
                self.assertEqual(self.search(self.org_admin, "?q=login").status_code, 200)
            return len(context)

        self.search(self.org_admin, "?q=login")  # warm up (content types, caches)
        before = queries()
        for number in range(8):
            task = self.make_task(f"Another login {number}")
            self.make_comment("login again", task=task)
        self.assertEqual(queries(), before)

    def test_the_queries_use_the_gin_indexes(self):
        """
        The expression of every query is the expression of the index (otherwise PostgreSQL
        cannot use it). Sequential scans are switched off so that a tiny test table still shows it.
        """
        query = search_query("login")
        cases = (
            (Project.objects, project_vector, "project_fts_gin_idx"),
            (Task.objects, task_vector, "task_fts_gin_idx"),
            (Comment.objects, comment_vector, "comment_fts_gin_idx"),
        )
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
        for manager, vector, index_name in cases:
            plan = manager.alias(fts=vector()).filter(fts=query).explain()
            self.assertIn(index_name, plan, plan)


class SearchThrottleTests(SearchAPITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def test_the_search_has_its_own_rate_per_user(self):
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {"search": "3/min"}):
            codes = [self.search(self.t_owner, "?q=login").status_code for _ in range(4)]
            another_user = self.search(self.t_member, "?q=login").status_code
        self.assertEqual(codes, [200, 200, 200, 429])
        self.assertEqual(another_user, 200)
