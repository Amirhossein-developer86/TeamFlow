from apps.comments.models import Comment

from .base import CommentAPITestCase


class CommentTenantIsolationTests(CommentAPITestCase):
    """Company B must never see or touch the comments of company A."""

    def setUp(self):
        super().setUp()
        self.comment = self.make_comment("Secret plan")
        self.make_other_company()

    def test_list_only_shows_the_comments_of_the_tenant_in_the_header(self):
        self.act_as(self.b_owner)
        response = self.call("get", self.comments_url(self.task_b.pk), self.org_b)
        self.assertEqual([c["body"] for c in response.data], ["Beta secret"])

    def test_the_header_of_a_foreign_tenant_is_refused(self):
        self.act_as(self.b_owner)
        self.assertEqual(self.call("get", self.comments_url(self.task.pk), self.org).status_code, 403)
        self.assertEqual(self.call("post", self.comments_url(self.task.pk), self.org, {"body": "x"}).status_code, 403)
        self.assertEqual(self.call("get", self.comment_url(self.comment.pk), self.org).status_code, 403)

    def test_a_task_of_another_tenant_is_404_even_with_my_own_header(self):
        self.act_as(self.b_owner)
        self.assertEqual(self.call("get", self.comments_url(self.task.pk), self.org_b).status_code, 404)
        self.assertEqual(self.call("post", self.comments_url(self.task.pk), self.org_b, {"body": "Sneaky"}).status_code, 404)
        self.assertFalse(Comment.objects.filter(body="Sneaky").exists())

    def test_a_comment_of_another_tenant_is_404(self):
        self.act_as(self.b_owner)
        for method, data in (("get", None), ("patch", {"body": "X"}), ("delete", None)):
            response = self.call(method, self.comment_url(self.comment.pk), self.org_b, data)
            self.assertEqual(response.status_code, 404, method)
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.body, "Secret plan")

    def test_users_of_company_a_cannot_reach_the_comments_of_company_b(self):
        self.act_as(self.org_owner)
        self.assertEqual(self.call("get", self.comment_url(self.comment_b.pk), self.org).status_code, 404)
        self.assertEqual(self.call("delete", self.comment_url(self.comment_b.pk), self.org).status_code, 404)
        self.assertTrue(Comment.objects.filter(pk=self.comment_b.pk).exists())
