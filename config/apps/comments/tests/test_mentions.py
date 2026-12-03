from django.test import SimpleTestCase

from apps.comments.api.v1.serializers import MAX_MENTIONS, MENTION_RE
from apps.comments.models import Comment
from apps.organizations.tests.base import Role as OrgRole

from .base import CommentAPITestCase


class MentionPatternTests(SimpleTestCase):
    def find(self, text):
        return MENTION_RE.findall(text)

    def test_finds_an_email_after_an_at_sign(self):
        self.assertEqual(self.find("hi @bob@acme.com please look"), ["bob@acme.com"])

    def test_finds_several_and_keeps_the_case_for_later_normalizing(self):
        self.assertEqual(self.find("@A@x.io and @b.c+d@sub.acme.co.uk"), ["A@x.io", "b.c+d@sub.acme.co.uk"])

    def test_stops_before_trailing_punctuation(self):
        for text in ("(@bob@acme.com)", "@bob@acme.com.", "@bob@acme.com,", "@bob@acme.com!"):
            self.assertEqual(self.find(text), ["bob@acme.com"], text)

    def test_a_plain_email_address_is_not_a_mention(self):
        self.assertEqual(self.find("write to bob@acme.com"), [])
        self.assertEqual(self.find("bob@acme.com"), [])

    def test_text_without_mentions(self):
        self.assertEqual(self.find("no mention @ here, nor @name"), [])


class MentionResolutionTests(CommentAPITestCase):
    def comment(self, body, user=None):
        response = self.post_comment(user or self.t_member, body)
        self.assertEqual(response.status_code, 201, response.data)
        return response

    def mentioned(self, response):
        return sorted(u["email"] for u in response.data["mentions"])

    def test_a_team_member_is_mentioned(self):
        response = self.comment("@t-admin@acme.com can you review?")
        self.assertEqual(self.mentioned(response), ["t-admin@acme.com"])
        comment = Comment.objects.get(pk=response.data["id"])
        self.assertEqual(list(comment.mentions.all()), [self.t_admin])

    def test_several_people_and_repeated_mentions(self):
        response = self.comment("@t-admin@acme.com @T-Owner@Acme.com and again @t-admin@acme.com")
        self.assertEqual(self.mentioned(response), ["t-admin@acme.com", "t-owner@acme.com"])

    def test_viewers_can_be_mentioned(self):
        self.assertEqual(self.mentioned(self.comment("@t-viewer@acme.com fyi")), ["t-viewer@acme.com"])

    def test_organization_admins_can_be_mentioned_without_being_in_the_team(self):
        response = self.comment("@org-admin@acme.com @org-owner@acme.com")
        self.assertEqual(self.mentioned(response), ["org-admin@acme.com", "org-owner@acme.com"])

    def test_a_member_who_cannot_see_the_task_is_not_mentioned(self):
        self.assertEqual(self.comment("@plain@acme.com hello").data["mentions"], [])

    def test_a_user_of_another_organization_is_not_mentioned(self):
        self.make_other_company()
        self.assertEqual(self.comment("@owner@beta.com hello").data["mentions"], [])

    def test_a_user_in_no_organization_is_not_mentioned(self):
        self.assertEqual(self.comment("@outsider@elsewhere.com hello").data["mentions"], [])

    def test_unknown_addresses_are_ignored(self):
        self.assertEqual(self.comment("@nobody@acme.com hello").data["mentions"], [])

    def test_inactive_users_are_not_mentioned(self):
        self.t_admin.is_active = False
        self.t_admin.save()
        self.assertEqual(self.comment("@t-admin@acme.com hello").data["mentions"], [])

    def test_the_author_does_not_mention_himself(self):
        response = self.comment("note to self @t-member@acme.com and @t-admin@acme.com")
        self.assertEqual(self.mentioned(response), ["t-admin@acme.com"])

    def test_a_plain_email_address_is_not_a_mention(self):
        self.assertEqual(self.comment("ask t-admin@acme.com").data["mentions"], [])

    def test_at_most_a_limited_number_of_mentions_count(self):
        users = []
        for index in range(MAX_MENTIONS + 5):
            user = self.make_user(f"bulk{index:02d}@acme.com")
            self.add_member(self.org, user, OrgRole.MEMBER)
            self.add_team_member(self.team, user)
            users.append(user)
        body = " ".join(f"@{user.email}" for user in users)
        self.assertEqual(len(self.comment(body).data["mentions"]), MAX_MENTIONS)

    def test_editing_recomputes_the_mentions(self):
        response = self.comment("@t-admin@acme.com first")
        url = self.comment_url(response.data["id"])
        self.act_as(self.t_member)

        edited = self.call("patch", url, self.org, {"body": "now @t-owner@acme.com instead"})
        self.assertEqual(self.mentioned(edited), ["t-owner@acme.com"])

        cleared = self.call("patch", url, self.org, {"body": "nobody anymore"})
        self.assertEqual(cleared.data["mentions"], [])
        self.assertEqual(Comment.objects.get(pk=response.data["id"]).mentions.count(), 0)

    def test_mentions_are_part_of_the_comment_list(self):
        self.comment("@t-admin@acme.com hi")
        self.act_as(self.t_viewer)
        listed = self.call("get", self.comments_url(self.task.pk), self.org).data
        self.assertEqual([u["email"] for u in listed[0]["mentions"]], ["t-admin@acme.com"])
