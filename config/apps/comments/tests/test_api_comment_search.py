from .base import CommentAPITestCase


class CommentSearchTests(CommentAPITestCase):
    """`GET /tasks/<id>/comments/?q=` searches the comments of that task (full-text, best match first)."""

    def setUp(self):
        super().setUp()
        self.first = self.make_comment("The redirect after login loops")
        self.second = self.make_comment("Login works, the redirect is fine now")
        self.third = self.make_comment("Please add a test")
        self.other_task = self.make_task("Another task")
        self.elsewhere = self.make_comment("Another login redirect", task=self.other_task)
        self.act_as(self.t_member)

    def get(self, query="", task=None):
        return self.call("get", self.comments_url((task or self.task).pk) + query, self.org)

    def ids(self, query="", task=None):
        response = self.get(query, task)
        self.assertEqual(response.status_code, 200, response.data)
        return [comment["id"] for comment in response.data]

    def test_without_q_the_comments_are_oldest_first(self):
        self.assertEqual(self.ids(), [self.first.pk, self.second.pk, self.third.pk])

    def test_only_the_matching_comments_of_this_task(self):
        self.assertEqual(sorted(self.ids("?q=redirect")), sorted([self.first.pk, self.second.pk]))
        self.assertEqual(self.ids("?q=redirect", task=self.other_task), [self.elsewhere.pk])

    def test_every_word_must_match_the_beginning_of_a_word(self):
        self.assertEqual(self.ids("?q=test"), [self.third.pk])
        self.assertEqual(sorted(self.ids("?q=red log")), sorted([self.first.pk, self.second.pk]))
        self.assertEqual(self.ids("?q=redirect zebra"), [])

    def test_text_without_a_word_matches_nothing(self):
        self.assertEqual(self.ids("?q=!!"), [])

    def test_the_viewer_can_search_and_a_user_of_no_team_gets_404(self):
        self.act_as(self.t_viewer)
        self.assertEqual(len(self.ids("?q=redirect")), 2)
        self.act_as(self.plain)
        self.assertEqual(self.get("?q=redirect").status_code, 404)

    def test_another_tenant_is_never_searched(self):
        self.make_other_company()
        self.assertEqual(self.ids("?q=secret"), [])
        self.act_as(self.b_owner)
        response = self.call("get", self.comments_url(self.task_b.pk) + "?q=secret", self.org_b)
        self.assertEqual([c["id"] for c in response.data], [self.comment_b.pk])
