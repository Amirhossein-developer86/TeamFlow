from django.core import mail
from django.test import TestCase, override_settings

from apps.accounts.models import User
from apps.accounts.tasks import send_password_reset_email, send_verification_email
from apps.accounts.utils import (
    email_verification_token_generator,
    get_user_from_uid,
    password_reset_token_generator,
)

from .base import extract_link_params


@override_settings(FRONTEND_URL="https://app.example.com")
class SendVerificationEmailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="u@example.com", password="Str0ng-Pass-123")

    def test_sends_email_with_valid_link(self):
        send_verification_email.delay(self.user.pk)

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["u@example.com"])
        self.assertIn("https://app.example.com/verify-email", message.body)
        uid, token = extract_link_params(message)
        self.assertEqual(get_user_from_uid(uid), self.user)
        self.assertTrue(email_verification_token_generator.check_token(self.user, token))

    def test_skips_already_verified_user(self):
        self.user.is_email_verified = True
        self.user.save()
        send_verification_email.delay(self.user.pk)
        self.assertEqual(len(mail.outbox), 0)

    def test_skips_unknown_user(self):
        send_verification_email.delay(999999)
        self.assertEqual(len(mail.outbox), 0)


@override_settings(FRONTEND_URL="https://app.example.com")
class SendPasswordResetEmailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="u@example.com", password="Str0ng-Pass-123")

    def test_sends_email_with_valid_link(self):
        send_password_reset_email.delay(self.user.pk)

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertIn("https://app.example.com/reset-password", message.body)
        _, token = extract_link_params(message)
        self.assertTrue(password_reset_token_generator.check_token(self.user, token))

    def test_skips_inactive_user(self):
        self.user.is_active = False
        self.user.save()
        send_password_reset_email.delay(self.user.pk)
        self.assertEqual(len(mail.outbox), 0)

    def test_skips_unknown_user(self):
        send_password_reset_email.delay(999999)
        self.assertEqual(len(mail.outbox), 0)
