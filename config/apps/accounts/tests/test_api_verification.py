from django.core import mail

from apps.accounts.models import User
from apps.accounts.utils import email_verification_token_generator, encode_uid

from .base import BaseAPITestCase, extract_link_params

VERIFY_URL = "/api/v1/auth/verify-email/"
RESEND_URL = "/api/v1/auth/resend-verification/"


class VerifyEmailAPITests(BaseAPITestCase):
    def setUp(self):
        self.user = self.create_user(verified=False)
        self.payload = {
            "uid": encode_uid(self.user),
            "token": email_verification_token_generator.make_token(self.user),
        }

    def test_verify_success(self):
        response = self.client.post(VERIFY_URL, self.payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_email_verified)

    def test_user_can_login_after_verification(self):
        self.assertEqual(self.login(self.user.email).status_code, 403)
        self.client.post(VERIFY_URL, self.payload, format="json")
        self.assertEqual(self.login(self.user.email).status_code, 200)

    def test_token_cannot_be_reused(self):
        self.client.post(VERIFY_URL, self.payload, format="json")
        again = self.client.post(VERIFY_URL, self.payload, format="json")
        self.assertEqual(again.status_code, 400)

    def test_invalid_token(self):
        response = self.client.post(VERIFY_URL, {**self.payload, "token": "bad-token"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_email_verified)

    def test_invalid_uid(self):
        response = self.client.post(VERIFY_URL, {**self.payload, "uid": "bad"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_token_of_another_user_is_rejected(self):
        other = self.create_user(email="other@example.com", verified=False)
        response = self.client.post(
            VERIFY_URL, {"uid": encode_uid(other), "token": self.payload["token"]}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_missing_fields(self):
        response = self.client.post(VERIFY_URL, {}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_full_flow_register_then_verify_from_email(self):
        self.client.post(
            "/api/v1/auth/register/",
            {
                "email": "flow@example.com",
                "password": self.password,
                "password_confirm": self.password,
            },
            format="json",
        )
        uid, token = extract_link_params(mail.outbox[-1])
        response = self.client.post(VERIFY_URL, {"uid": uid, "token": token}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(User.objects.get(email="flow@example.com").is_email_verified)


class ResendVerificationAPITests(BaseAPITestCase):
    def test_resend_for_unverified_user(self):
        user = self.create_user(verified=False)
        response = self.client.post(RESEND_URL, {"email": user.email}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_resend_is_case_insensitive(self):
        self.create_user(email="user@example.com", verified=False)
        self.client.post(RESEND_URL, {"email": "USER@example.com"}, format="json")
        self.assertEqual(len(mail.outbox), 1)

    def test_no_email_for_verified_user(self):
        user = self.create_user(verified=True)
        response = self.client.post(RESEND_URL, {"email": user.email}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_same_response_for_unknown_email(self):
        known = self.create_user(verified=False)
        r1 = self.client.post(RESEND_URL, {"email": known.email}, format="json")
        r2 = self.client.post(RESEND_URL, {"email": "ghost@example.com"}, format="json")
        self.assertEqual(r1.status_code, r2.status_code)
        self.assertEqual(r1.data, r2.data)

    def test_invalid_email_format(self):
        response = self.client.post(RESEND_URL, {"email": "nope"}, format="json")
        self.assertEqual(response.status_code, 400)
