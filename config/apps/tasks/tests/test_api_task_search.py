from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.projects.search import MAX_QUERY_LENGTH

from .base import TaskAPITestCase


class TaskSearchTests(TaskAPITestCase):
    """`GET /tasks/?q=` is a full-text search (PostgreSQL), best match first."""

    def setUp(self):
        super().setUp()
        self.bug = self.make_task("Fix login bug", description="Users cannot reset password", priority=4)
        self.dark = self.make_task("Dark mode", description="Add a login screen theme", priority=2)
        self.docs = self.make_task("Write docs", description="Explain the API", priority=1)
        self.act_as(self.t_owner)

    def get(self, query=""):
        return self.call("get", self.tasks_url() + query, self.org)

    def found(self, query=""):
        response = self.get(query)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["results"] if isinstance(response.data, dict) else response.data
        return [task["title"] for task in data]

    def test_without_q_nothing_changes(self):
        self.assertEqual(sorted(self.found()), ["Dark mode", "Fix login bug", "Write docs"])

    def test_finds_by_the_beginning_of_a_word_in_the_title_or_the_description(self):
        self.assertEqual(self.found("?q=dar"), ["Dark mode"])
        self.assertEqual(self.found("?q=explain"), ["Write docs"])  # description

    def test_every_word_must_match(self):
        self.assertEqual(self.found("?q=log bu"), ["Fix login bug"])
        self.assertEqual(self.found("?q=log zebra"), [])

    def test_the_best_match_comes_first(self):
        # "login" is in the title of one task and in the description of another
        self.assertEqual(self.found("?q=login"), ["Fix login bug", "Dark mode"])

    def test_ordering_overrides_the_relevance(self):
        self.assertEqual(self.found("?q=login&ordering=title"), ["Dark mode", "Fix login bug"])
        self.assertEqual(self.found("?q=login&ordering=-priority"), ["Fix login bug", "Dark mode"])
        self.assertEqual(self.found("?q=login&ordering=priority"), ["Dark mode", "Fix login bug"])

    def test_it_combines_with_the_filters_and_the_pagination(self):
        self.assertEqual(self.found("?q=login&priority=2"), ["Dark mode"])
        self.assertEqual(self.found(f"?q=login&column={self.doing.pk}"), [])
        page = self.get("?q=login&limit=1").data
        self.assertEqual((page["count"], [t["title"] for t in page["results"]]), (2, ["Fix login bug"]))
        second = self.get("?q=login&limit=1&offset=1").data
        self.assertEqual([t["title"] for t in second["results"]], ["Dark mode"])

    def test_text_without_a_word_matches_nothing(self):
        self.assertEqual(self.found("?q=!!"), [])
        self.assertEqual(self.found("?q=%27%3B%20DROP%20TABLE%20tasks_task%3B%20--"), [])

    def test_a_blank_q_is_no_search(self):
        self.assertEqual(len(self.found("?q=%20%20")), 3)

    def test_a_too_long_q_is_a_400_that_names_the_parameter(self):
        response = self.get("?q=" + "x" * (MAX_QUERY_LENGTH + 1))
        self.assertEqual(response.status_code, 400)
        self.assertIn("q", response.data)

    def test_a_task_of_a_hidden_team_is_not_found(self):
        secret = self.make_team(self.org, "Secret")
        vault = self.make_project(secret, "Vault")
        self.make_task("Secret login plan", project=vault)
        self.assertEqual(self.found("?q=secret"), [])  # t_owner is not in that team
        self.act_as(self.org_admin)
        self.assertEqual(self.found("?q=secret"), ["Secret login plan"])

    def test_the_search_does_not_add_queries(self):
        def count(query):
            with CaptureQueriesContext(connection) as context:
                self.get(query)
            return len(context)

        count("")  # warm up
        self.assertEqual(count("?q=login"), count(""))

    def test_the_labels_keep_the_simple_search(self):
        self.make_label("backend")
        names = [label["name"] for label in self.call("get", self.labels_url() + "?q=back", self.org).data]
        self.assertEqual(names, ["backend"])
