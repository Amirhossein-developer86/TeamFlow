import datetime

from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from apps.notifications.consumers import (
    CLOSE_BAD_REQUEST,
    CLOSE_FORBIDDEN,
    CLOSE_UNAUTHENTICATED,
    NotificationConsumer,
)
from apps.notifications.models import Notification
from apps.notifications.routing import websocket_urlpatterns
from apps.notifications.tasks import deliver_notifications
from apps.organizations.models import Membership, Organization
from apps.projects.models import Project
from apps.projects.services import create_default_columns
from apps.tasks.models import Task
from apps.teams.models import Team, TeamMembership

User = get_user_model()
PATH = "/ws/v1/notifications/"


class NotificationSocketTestCase(TransactionTestCase):
    """
    The consumer reads the database from its own thread, so these tests really
    commit (TransactionTestCase) instead of living inside one transaction.

    Company "Acme" (slug `acme`) with a team, a project and a task, and the
    users: `member` and `admin` (team members) and `outsider` (in no organization).
    """

    def setUp(self):
        self.org = Organization.objects.create(name="Acme")
        self.member = self.make_user("member@acme.com", self.org)
        self.admin = self.make_user("admin@acme.com", self.org)
        self.outsider = self.make_user("outsider@elsewhere.com")

        self.team = Team.objects.create(organization=self.org, name="Backend")
        for user in (self.member, self.admin):
            TeamMembership.objects.create(team=self.team, user=user)
        self.project = Project.objects.create(organization=self.org, team=self.team, name="Website")
        create_default_columns(self.project)
        self.task = self.make_task("Fix login")

    # helpers (synchronous: call them with `await sync_to_async(...)(...)`)
    @staticmethod
    def make_user(email, organization=None):
        user = User.objects.create_user(email=email, password="Str0ng-Pass-123", is_email_verified=True)
        if organization is not None:
            Membership.objects.create(organization=organization, user=user)
        return user

    def make_task(self, title, **extra):
        return Task.objects.create(
            organization=self.org,
            project=self.project,
            column=self.project.columns.order_by("position", "id").first(),
            title=title,
            **extra,
        )

    def make_notification(self, recipient=None, task=None, **extra):
        return Notification.objects.create(
            organization=self.org,
            recipient=recipient or self.member,
            task=task or self.task,
            type=Notification.Type.TASK_ASSIGNED,
            message=extra.pop("message", "Hello"),
            **extra,
        )

    @staticmethod
    def token(user):
        return str(AccessToken.for_user(user))

    def communicator(self, token=None, organization=None, user=None):
        query = []
        token = token if token is not None else (self.token(user or self.member))
        if token:
            query.append(f"token={token}")
        organization = self.org.pk if organization is None else organization
        if organization:
            query.append(f"organization={organization}")
        return WebsocketCommunicator(NotificationConsumer.as_asgi(), f"{PATH}?{'&'.join(query)}")

    async def connect(self, **kwargs):
        communicator = self.communicator(**kwargs)
        connected, code = await communicator.connect()
        self.assertTrue(connected, code)
        return communicator

    async def assert_refused(self, communicator, code):
        connected, close_code = await communicator.connect()
        self.assertFalse(connected)
        self.assertEqual(close_code, code)


class RoutingTests(TransactionTestCase):
    def test_the_consumer_is_served_at_ws_v1_notifications(self):
        self.assertEqual(len(websocket_urlpatterns), 1)
        self.assertIsNotNone(websocket_urlpatterns[0].pattern.match("ws/v1/notifications/"))
        self.assertIsNone(websocket_urlpatterns[0].pattern.match("ws/v1/other/"))


class ConnectTests(NotificationSocketTestCase):
    async def test_a_member_connects_and_gets_the_unread_count(self):
        await sync_to_async(self.make_notification)()
        read = await sync_to_async(self.make_notification)()
        await sync_to_async(read.mark_read)()
        await sync_to_async(self.make_notification)(recipient=self.admin)  # not mine

        communicator = await self.connect()
        self.assertEqual(await communicator.receive_json_from(), {"type": "connection.ready", "unread_count": 1})
        await communicator.disconnect()

    async def test_the_organization_can_be_given_by_slug(self):
        communicator = await self.connect(organization=self.org.slug)
        self.assertEqual((await communicator.receive_json_from())["type"], "connection.ready")
        await communicator.disconnect()

    async def test_the_unread_count_hides_tasks_I_cannot_see(self):
        await sync_to_async(self.make_notification)()
        await sync_to_async(TeamMembership.objects.filter(user=self.member).delete)()
        communicator = await self.connect()
        self.assertEqual((await communicator.receive_json_from())["unread_count"], 0)
        await communicator.disconnect()

    # authentication
    async def test_a_missing_token_is_refused(self):
        await self.assert_refused(self.communicator(token=""), CLOSE_UNAUTHENTICATED)

    async def test_a_garbage_token_is_refused(self):
        await self.assert_refused(self.communicator(token="not-a-token"), CLOSE_UNAUTHENTICATED)

    async def test_an_expired_token_is_refused(self):
        token = AccessToken.for_user(self.member)
        token.set_exp(lifetime=-datetime.timedelta(seconds=30))
        await self.assert_refused(self.communicator(token=str(token)), CLOSE_UNAUTHENTICATED)

    async def test_a_refresh_token_is_not_an_access_token(self):
        refresh = await sync_to_async(lambda: str(RefreshToken.for_user(self.member)))()  # stored in the blacklist app
        await self.assert_refused(self.communicator(token=refresh), CLOSE_UNAUTHENTICATED)

    async def test_an_inactive_user_is_refused(self):
        token = self.token(self.member)
        await sync_to_async(User.objects.filter(pk=self.member.pk).update)(is_active=False)
        await self.assert_refused(self.communicator(token=token), CLOSE_UNAUTHENTICATED)

    async def test_a_token_of_a_deleted_user_is_refused(self):
        token = self.token(self.outsider)
        await sync_to_async(self.outsider.delete)()
        await self.assert_refused(self.communicator(token=token), CLOSE_UNAUTHENTICATED)

    # tenant
    async def test_the_organization_is_required(self):
        communicator = WebsocketCommunicator(
            NotificationConsumer.as_asgi(), f"{PATH}?token={self.token(self.member)}"
        )
        await self.assert_refused(communicator, CLOSE_BAD_REQUEST)

    async def test_a_user_outside_the_organization_is_refused(self):
        await self.assert_refused(self.communicator(user=self.outsider), CLOSE_FORBIDDEN)

    async def test_an_unknown_organization_is_refused_like_a_foreign_one(self):
        await self.assert_refused(self.communicator(organization=999999), CLOSE_FORBIDDEN)
        await self.assert_refused(self.communicator(organization="no-such-company"), CLOSE_FORBIDDEN)
        await self.assert_refused(self.communicator(organization="9" * 30), CLOSE_FORBIDDEN)

    async def test_a_member_of_another_company_cannot_listen_to_this_one(self):
        other = await sync_to_async(Organization.objects.create)(name="Beta")
        beta_user = await sync_to_async(self.make_user)("owner@beta.com", other)
        await self.assert_refused(self.communicator(user=beta_user), CLOSE_FORBIDDEN)
        communicator = await self.connect(user=beta_user, organization=other.pk)  # his own tenant is fine
        await communicator.disconnect()

    async def test_an_inactive_organization_is_refused(self):
        await sync_to_async(Organization.objects.filter(pk=self.org.pk).update)(is_active=False)
        await self.assert_refused(self.communicator(), CLOSE_FORBIDDEN)


class MessagesTests(NotificationSocketTestCase):
    async def test_ping_is_answered_with_pong(self):
        communicator = await self.connect()
        await communicator.receive_json_from()  # connection.ready
        await communicator.send_json_to({"type": "ping"})
        self.assertEqual(await communicator.receive_json_from(), {"type": "pong"})
        await communicator.disconnect()

    async def test_anything_else_is_an_error_message(self):
        communicator = await self.connect()
        await communicator.receive_json_from()
        await communicator.send_json_to({"type": "mark_read", "id": 1})
        message = await communicator.receive_json_from()
        self.assertEqual(message["type"], "error")
        await communicator.disconnect()

    async def test_a_new_notification_is_pushed(self):
        communicator = await self.connect()
        await communicator.receive_json_from()  # connection.ready

        notification = await sync_to_async(self.make_notification)(actor=self.admin, message="Hi there")
        await sync_to_async(deliver_notifications)([notification.pk])

        message = await communicator.receive_json_from()
        self.assertEqual(message["type"], "notification.created")
        self.assertEqual(message["unread_count"], 1)
        self.assertEqual(message["notification"]["id"], notification.pk)
        self.assertEqual(message["notification"]["message"], "Hi there")
        self.assertEqual(message["notification"]["actor"]["email"], "admin@acme.com")
        await communicator.disconnect()

    async def test_assigning_a_task_pushes_it_through_celery_end_to_end(self):
        communicator = await self.connect()
        await communicator.receive_json_from()

        # signal -> Notification row -> on_commit -> Celery (eager in tests) -> channel layer -> socket
        task = await sync_to_async(self.make_task)("Card", assignee=self.member)

        message = await communicator.receive_json_from()
        self.assertEqual(message["type"], "notification.created")
        self.assertEqual(message["notification"]["type"], Notification.Type.TASK_ASSIGNED)
        self.assertEqual(message["notification"]["task"], task.pk)
        await communicator.disconnect()

    async def test_other_users_notifications_are_never_pushed_to_me(self):
        mine = await self.connect()
        await mine.receive_json_from()

        theirs = await sync_to_async(self.make_notification)(recipient=self.admin)
        await sync_to_async(deliver_notifications)([theirs.pk])
        self.assertTrue(await mine.receive_nothing())
        await mine.disconnect()

    async def test_notifications_of_another_tenant_are_never_pushed_to_this_connection(self):
        other = await sync_to_async(Organization.objects.create)(name="Beta")
        await sync_to_async(Membership.objects.create)(organization=other, user=self.member)
        team = await sync_to_async(Team.objects.create)(organization=other, name="Ops")
        project = await sync_to_async(Project.objects.create)(organization=other, team=team, name="Beta site")
        await sync_to_async(create_default_columns)(project)
        task = await sync_to_async(Task.objects.create)(
            organization=other,
            project=project,
            column=await sync_to_async(project.columns.first)(),
            title="Beta task",
        )

        acme = await self.connect()  # the same user, connected to Acme
        await acme.receive_json_from()
        notification = await sync_to_async(Notification.objects.create)(
            organization=other,
            recipient=self.member,
            task=task,
            type=Notification.Type.TASK_ASSIGNED,
            message="Beta only",
        )
        await sync_to_async(deliver_notifications)([notification.pk])
        self.assertTrue(await acme.receive_nothing())

        beta = await self.connect(organization=other.pk)  # connected to Beta he receives it
        await beta.receive_json_from()
        await sync_to_async(deliver_notifications)([notification.pk])
        self.assertEqual((await beta.receive_json_from())["notification"]["message"], "Beta only")
        await acme.disconnect()
        await beta.disconnect()

    async def test_every_tab_of_the_same_user_gets_the_notification(self):
        first = await self.connect()
        second = await self.connect()
        await first.receive_json_from()
        await second.receive_json_from()

        notification = await sync_to_async(self.make_notification)()
        await sync_to_async(deliver_notifications)([notification.pk])
        self.assertEqual((await first.receive_json_from())["notification"]["id"], notification.pk)
        self.assertEqual((await second.receive_json_from())["notification"]["id"], notification.pk)
        await first.disconnect()
        await second.disconnect()

    async def test_nothing_is_pushed_after_disconnecting(self):
        communicator = await self.connect()
        await communicator.receive_json_from()
        await communicator.disconnect()

        notification = await sync_to_async(self.make_notification)()
        sent = await sync_to_async(deliver_notifications)([notification.pk])
        self.assertEqual(sent, 1)  # delivering to a group nobody listens to is harmless
