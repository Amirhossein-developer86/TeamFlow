from django.core import mail

from apps.accounts.models import User

from .base import BaseAPITestCase

URL = "/api/v1/auth/register/"


class RegisterAPITests(BaseAPITestCase):
    def payload(self, **overrides):
        data = {
            "email": "new@example.com",
            "first_name": "New",
            "last_name": "User",
            "password": self.password,
            "password_confirm": self.password,
        }
        data.update(overrides)
        return data

    def test_register_success(self):
        response = self.client.post(URL, self.payload(), format="json")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["email"], "new@example.com")
        self.assertNotIn("password", response.data)
        self.assertNotIn("password_confirm", response.data)
        user = User.objects.get(email="new@example.com")
        self.assertFalse(user.is_email_verified)
        self.assertTrue(user.check_password(self.password))

    def test_register_sends_verification_email(self):
        self.client.post(URL, self.payload(), format="json")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["new@example.com"])

    def test_email_is_stored_lowercase(self):
        self.client.post(URL, self.payload(email="MiXed@Example.COM"), format="json")
        self.assertTrue(User.objects.filter(email="mixed@example.com").exists())

    def test_duplicate_email_is_rejected_case_insensitively(self):
        self.create_user(email="taken@example.com")
        response = self.client.post(URL, self.payload(email="TAKEN@example.com"), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)
        self.assertEqual(User.objects.count(), 1)

    def test_password_mismatch_is_rejected(self):
        response = self.client.post(URL, self.payload(password_confirm="Different-123"), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("password_confirm", response.data)

    def test_weak_password_is_rejected(self):
        response = self.client.post(
            URL, self.payload(password="12345678", password_confirm="12345678"), format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("non_field_errors", response.data)

    def test_missing_fields_are_rejected(self):
        response = self.client.post(URL, {}, format="json")
        self.assertEqual(response.status_code, 400)
        for field in ("email", "password", "password_confirm"):
            self.assertIn(field, response.data)

    def test_invalid_email_is_rejected(self):
        response = self.client.post(URL, self.payload(email="not-an-email"), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)

    def test_cannot_register_as_verified_or_staff(self):
        self.client.post(
            URL,
            self.payload(is_email_verified=True, is_staff=True, is_superuser=True),
            format="json",
        )
        user = User.objects.get(email="new@example.com")
        self.assertFalse(user.is_email_verified)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
