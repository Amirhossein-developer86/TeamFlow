from .base import BaseAPITestCase

ME_URL = "/api/v1/auth/me/"


class MeAPITests(BaseAPITestCase):
    def test_get_me(self):
        user, _ = self.authenticate()
        response = self.client.get(ME_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["email"], user.email)
        self.assertEqual(response.data["id"], user.pk)
        self.assertTrue(response.data["is_email_verified"])
        self.assertNotIn("password", response.data)

    def test_patch_names(self):
        user, _ = self.authenticate()
        response = self.client.patch(ME_URL, {"first_name": "Ada", "last_name": "Lovelace"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        user.refresh_from_db()
        self.assertEqual((user.first_name, user.last_name), ("Ada", "Lovelace"))

    def test_email_and_verified_flag_are_read_only(self):
        user, _ = self.authenticate()
        self.client.patch(ME_URL, {"email": "hacker@example.com", "is_email_verified": False}, format="json")
        user.refresh_from_db()
        self.assertEqual(user.email, "user@example.com")
        self.assertTrue(user.is_email_verified)

    def test_requires_authentication(self):
        self.assertEqual(self.client.get(ME_URL).status_code, 401)
