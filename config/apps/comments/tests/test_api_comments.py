from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.comments.models import Comment

from .base import CommentAPITestCase, TeamRole


class CommentCreateTests(CommentAPITestCase):
    def test_requires_authentication(self):
        self.assertEqual(self.post_comment(None, "Hi").status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_member)
        response = self.client.post(self.comments_url(self.task.pk), {"body": "Hi"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_member_comments_on_a_task(self):
        response = self.post_comment(self.t_member, "Please check the redirect")
        self.assertEqual(response.status_code, 201, response.data)
        data = response.data
        self.assertEqual(data["body"], "Please check the redirect")
        self.assertEqual(data["task"], self.task.pk)
        self.assertEqual(data["author"]["id"], self.t_member.pk)
        self.assertEqual(data["author"]["email"], "t-member@acme.com")
        self.assertEqual(data["mentions"], [])
        self.assertIn("created_at", data)
        comment = Comment.objects.get(pk=data["id"])
        self.assertEqual(comment.organization, self.org)
        self.assertEqual(comment.task, self.task)
        self.assertEqual(comment.author, self.t_member)

    def test_every_writer_can_comment_viewer_cannot(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.org_admin, self.org_owner):
            self.assertEqual(self.post_comment(user, "Hi").status_code, 201, user.email)
        self.assertEqual(self.post_comment(self.t_viewer, "Nope").status_code, 403)
        self.assertFalse(Comment.objects.filter(body="Nope").exists())

    def test_user_who_cannot_see_the_task_gets_404(self):
        self.assertEqual(self.post_comment(self.plain, "Hi").status_code, 404)  # in no team

    def test_outsider_is_refused_by_the_tenant_check(self):
        self.assertEqual(self.post_comment(self.outsider, "Hi").status_code, 403)

    def test_unknown_task_is_404(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("post", self.comments_url(999999), self.org, {"body": "Hi"}).status_code, 404)

    def test_huge_task_id_is_404_not_a_server_error(self):
        self.act_as(self.t_member)
        url = f"/api/v1/tasks/{'9' * 25}/comments/"
        self.assertEqual(self.call("post", url, self.org, {"body": "Hi"}).status_code, 404)

    def test_body_is_required_and_cannot_be_blank(self):
        for body in (None, "", "   "):
            data = {} if body is None else {"body": body}
            self.act_as(self.t_member)
            response = self.call("post", self.comments_url(self.task.pk), self.org, data)
            self.assertEqual(response.status_code, 400, data)
            self.assertIn("body", response.data)
        self.assertEqual(Comment.objects.count(), 0)

    def test_body_has_a_maximum_length(self):
        self.assertEqual(self.post_comment(self.t_member, "x" * 5000).status_code, 201)
        self.assertEqual(self.post_comment(self.t_member, "x" * 5001).status_code, 400)

    def test_body_is_stripped(self):
        response = self.post_comment(self.t_member, "  hello  ")
        self.assertEqual(response.data["body"], "hello")

    def test_author_task_and_mentions_cannot_be_set_from_the_body(self):
        self.act_as(self.t_member)
        response = self.call(
            "post",
            self.comments_url(self.task.pk),
            self.org,
            {"body": "Hi", "author": self.t_owner.pk, "task": 999999, "mentions": [self.t_owner.pk]},
        )
        self.assertEqual(response.status_code, 201)
        comment = Comment.objects.get(pk=response.data["id"])
        self.assertEqual(comment.author, self.t_member)
        self.assertEqual(comment.task, self.task)
        self.assertEqual(comment.mentions.count(), 0)

    def test_can_comment_on_a_subtask(self):
        subtask = self.make_task("Subtask", parent=self.task, column=self.todo)
        self.assertEqual(self.post_comment(self.t_member, "On the subtask", task=subtask).status_code, 201)


class CommentListTests(CommentAPITestCase):
    def get(self, user, task=None):
        task = task or self.task
        self.act_as(user)
        return self.call("get", self.comments_url(task.pk), self.org)

    def test_requires_authentication(self):
        self.assertEqual(self.get(None).status_code, 401)

    def test_lists_the_comments_of_the_task_oldest_first(self):
        self.make_comment("first")
        self.make_comment("second", author=self.t_admin)
        self.make_comment("elsewhere", task=self.make_task("Other"))
        response = self.get(self.t_member)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c["body"] for c in response.data], ["first", "second"])
        self.assertEqual(response.data[1]["author"]["email"], "t-admin@acme.com")

    def test_everybody_who_sees_the_task_can_read(self):
        self.make_comment()
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin):
            self.assertEqual(len(self.get(user).data), 1, user.email)

    def test_plain_member_without_a_team_gets_404_and_outsider_403(self):
        self.assertEqual(self.get(self.plain).status_code, 404)
        self.assertEqual(self.get(self.outsider).status_code, 403)

    def test_empty_list(self):
        self.assertEqual(self.get(self.t_member).data, [])

    def test_the_number_of_queries_does_not_grow_with_the_comments(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.get(self.t_member).status_code, 200)
            return len(queries)

        first = self.make_comment("one")
        first.mentions.add(self.t_admin)
        baseline = count()
        for index in range(5):
            comment = self.make_comment(f"more {index}", author=self.t_admin)
            comment.mentions.add(self.t_owner, self.t_member)
        self.assertEqual(count(), baseline)


class CommentDetailTests(CommentAPITestCase):
    def setUp(self):
        super().setUp()
        self.comment = self.make_comment("Original", author=self.t_member)

    def call_detail(self, method, user, data=None):
        self.act_as(user)
        return self.call(method, self.comment_url(self.comment.pk), self.org, data)

    # read
    def test_everybody_who_sees_the_task_can_read_a_comment(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin):
            response = self.call_detail("get", user)
            self.assertEqual(response.status_code, 200, user.email)
            self.assertEqual(response.data["body"], "Original")

    def test_requires_authentication(self):
        self.assertEqual(self.call_detail("get", None).status_code, 401)

    def test_user_who_cannot_see_the_task_gets_404(self):
        self.assertEqual(self.call_detail("get", self.plain).status_code, 404)

    def test_unknown_and_huge_ids_are_404(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("get", self.comment_url(999999), self.org).status_code, 404)
        self.assertEqual(self.call("get", f"/api/v1/comments/{'9' * 25}/", self.org).status_code, 404)

    # edit
    def test_author_edits_his_comment(self):
        before = self.comment.updated_at
        response = self.call_detail("patch", self.t_member, {"body": "Edited"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["body"], "Edited")
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.body, "Edited")
        self.assertGreater(self.comment.updated_at, before)

    def test_nobody_edits_the_comment_of_somebody_else(self):
        for user in (self.t_owner, self.t_admin, self.org_owner, self.org_admin):
            self.assertEqual(self.call_detail("patch", user, {"body": "Hacked"}).status_code, 403, user.email)
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.body, "Original")

    def test_viewer_cannot_edit_even_his_own_comment(self):
        mine = self.make_comment("Mine", author=self.t_viewer)  # he was a writer once
        self.act_as(self.t_viewer)
        response = self.call("patch", self.comment_url(mine.pk), self.org, {"body": "Edit"})
        self.assertEqual(response.status_code, 403)

    def test_edit_validates_the_body(self):
        for body in ("", "   ", "x" * 5001):
            self.assertEqual(self.call_detail("patch", self.t_member, {"body": body}).status_code, 400)
        self.assertEqual(self.call_detail("patch", self.t_member, {}).status_code, 400)

    def test_only_the_body_can_be_edited(self):
        self.call_detail("patch", self.t_member, {"body": "Edited", "author": self.t_owner.pk, "task": 1})
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.author, self.t_member)
        self.assertEqual(self.comment.task, self.task)

    def test_saving_the_same_text_changes_nothing(self):
        before = self.comment.updated_at
        self.assertEqual(self.call_detail("patch", self.t_member, {"body": "Original"}).status_code, 200)
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.updated_at, before)

    def test_put_is_not_allowed(self):
        self.assertEqual(self.call_detail("put", self.t_member, {"body": "x"}).status_code, 405)

    # delete
    def test_author_deletes_his_comment(self):
        self.assertEqual(self.call_detail("delete", self.t_member).status_code, 204)
        self.assertFalse(Comment.objects.filter(pk=self.comment.pk).exists())

    def test_team_owner_admin_and_organization_admins_delete_any_comment(self):
        for user in (self.t_owner, self.t_admin, self.org_owner, self.org_admin):
            comment = self.make_comment("To delete", author=self.t_member)
            self.act_as(user)
            response = self.call("delete", self.comment_url(comment.pk), self.org)
            self.assertEqual(response.status_code, 204, user.email)

    def test_member_cannot_delete_the_comment_of_somebody_else(self):
        other = self.make_user("other-member@acme.com")
        self.add_member(self.org, other)
        self.add_team_member(self.team, other, TeamRole.MEMBER)
        self.assertEqual(self.call_detail("delete", other).status_code, 403)
        self.assertTrue(Comment.objects.filter(pk=self.comment.pk).exists())

    def test_viewer_cannot_delete(self):
        self.assertEqual(self.call_detail("delete", self.t_viewer).status_code, 403)

    def test_user_who_cannot_see_the_task_cannot_delete(self):
        self.assertEqual(self.call_detail("delete", self.plain).status_code, 404)
        self.assertTrue(Comment.objects.filter(pk=self.comment.pk).exists())


class CommentPaginationTests(CommentAPITestCase):
    def setUp(self):
        super().setUp()
        self.task = self.make_task("Fix login")
        for index in range(5):
            self.make_comment(f"Comment {index}", task=self.task)

    def get(self, query=""):
        self.act_as(self.t_member)
        return self.call("get", self.comments_url(self.task.pk) + query, self.org)

    def test_without_a_limit_the_list_is_a_plain_array(self):
        self.assertEqual(len(self.get().data), 5)

    def test_with_a_limit_it_is_a_page_in_the_same_order(self):
        page = self.get("?limit=2&offset=1").data
        self.assertEqual(page["count"], 5)
        self.assertEqual([c["body"] for c in page["results"]], ["Comment 1", "Comment 2"])

    def test_one_comment_ignores_the_list_parameters(self):
        comment = Comment.objects.first()
        self.act_as(self.t_member)
        response = self.call("get", self.comment_url(comment.pk) + "?limit=1&ordering=x", self.org)
        self.assertEqual(response.status_code, 200)
