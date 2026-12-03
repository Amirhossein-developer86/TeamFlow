from apps.accounts.models import User
from apps.comments.models import Comment

from .base import CommentAPITestCase


class CommentModelTests(CommentAPITestCase):
    def test_str_is_the_start_of_the_text(self):
        self.assertEqual(str(self.make_comment("x" * 100)), "x" * 60)

    def test_comments_are_ordered_oldest_first(self):
        first = self.make_comment("first")
        second = self.make_comment("second")
        self.assertEqual(list(Comment.objects.filter(task=self.task)), [first, second])

    def test_comments_belong_to_one_task(self):
        other = self.make_task("Other")
        mine, theirs = self.make_comment("mine"), self.make_comment("theirs", task=other)
        self.assertEqual(list(self.task.comments.all()), [mine])
        self.assertEqual(list(other.comments.all()), [theirs])

    def test_deleting_the_task_deletes_its_comments(self):
        self.make_comment()
        self.task.delete()
        self.assertEqual(Comment.objects.count(), 0)

    def test_deleting_the_author_keeps_the_comment(self):
        author = self.make_user("leaving@acme.com")
        comment = self.make_comment(author=author)
        author.delete()
        comment.refresh_from_db()
        self.assertIsNone(comment.author)

    def test_mentions_are_users(self):
        comment = self.make_comment()
        comment.mentions.add(self.t_admin)
        self.assertEqual(list(comment.mentions.all()), [self.t_admin])
        self.assertEqual(list(self.t_admin.mentioned_in_comments.all()), [comment])

    def test_deleting_a_mentioned_user_keeps_the_comment(self):
        user = self.make_user("gone@acme.com")
        comment = self.make_comment()
        comment.mentions.add(user)
        User.objects.filter(pk=user.pk).delete()
        self.assertEqual(comment.mentions.count(), 0)
        self.assertTrue(Comment.objects.filter(pk=comment.pk).exists())
