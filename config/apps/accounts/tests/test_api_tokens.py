from .base import BaseAPITestCase

REFRESH_URL = "/api/v1/auth/token/refresh/"
LOGOUT_URL = "/api/v1/auth/logout/"
ME_URL = "/api/v1/auth/me/"


class RefreshTokenAPITests(BaseAPITestCase):
    def test_refresh_returns_new_access_and_rotated_refresh(self):
        _, tokens = self.authenticate()
        response = self.client.post(REFRESH_URL, {"refresh": tokens["refresh"]}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.assertNotEqual(response.data["refresh"], tokens["refresh"])

    def test_old_refresh_token_is_blacklisted_after_rotation(self):
        _, tokens = self.authenticate()
        self.client.post(REFRESH_URL, {"refresh": tokens["refresh"]}, format="json")

        again = self.client.post(REFRESH_URL, {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(again.status_code, 401)

    def test_invalid_refresh_token(self):
        response = self.client.post(REFRESH_URL, {"refresh": "garbage"}, format="json")
        self.assertEqual(response.status_code, 401)

    def test_access_token_cannot_be_used_as_refresh(self):
        _, tokens = self.authenticate()
        response = self.client.post(REFRESH_URL, {"refresh": tokens["access"]}, format="json")
        self.assertEqual(response.status_code, 401)


class LogoutAPITests(BaseAPITestCase):
    def test_logout_blacklists_refresh_token(self):
        _, tokens = self.authenticate()
        response = self.client.post(LOGOUT_URL, {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(response.status_code, 200, response.data)

        refresh = self.client.post(REFRESH_URL, {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(refresh.status_code, 401)

    def test_logout_works_without_access_token(self):
        user = self.create_user()
        tokens = self.login(user.email).data
        self.client.credentials()  # no Authorization header
        response = self.client.post(LOGOUT_URL, {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(response.status_code, 200)

    def test_logout_with_invalid_token(self):
        response = self.client.post(LOGOUT_URL, {"refresh": "garbage"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_logout_twice_with_same_token_fails(self):
        _, tokens = self.authenticate()
        self.client.post(LOGOUT_URL, {"refresh": tokens["refresh"]}, format="json")
        second = self.client.post(LOGOUT_URL, {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(second.status_code, 400)

    def test_logout_requires_refresh_field(self):
        response = self.client.post(LOGOUT_URL, {}, format="json")
        self.assertEqual(response.status_code, 400)


class JWTAuthenticationTests(BaseAPITestCase):
    def test_protected_endpoint_requires_token(self):
        response = self.client.get(ME_URL)
        self.assertEqual(response.status_code, 401)

    def test_protected_endpoint_rejects_invalid_token(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
        response = self.client.get(ME_URL)
        self.assertEqual(response.status_code, 401)

    def test_protected_endpoint_accepts_valid_token(self):
        self.authenticate()
        response = self.client.get(ME_URL)
        self.assertEqual(response.status_code, 200)
