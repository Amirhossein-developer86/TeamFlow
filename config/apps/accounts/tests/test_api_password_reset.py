from django.core import mail

from .base import BaseAPITestCase, extract_link_params

REQUEST_URL = "/api/v1/auth/password-reset/"
CONFIRM_URL = "/api/v1/auth/password-reset/confirm/"
REFRESH_URL = "/api/v1/auth/token/refresh/"
NEW_PASSWORD = "Brand-New-Pass-789"


class PasswordResetRequestAPITests(BaseAPITestCase):
    def test_sends_email_for_existing_user(self):
        user = self.create_user()
        response = self.client.post(REQUEST_URL, {"email": user.email}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [user.email])

    def test_same_response_for_unknown_email(self):
        user = self.create_user()
        r1 = self.client.post(REQUEST_URL, {"email": user.email}, format="json")
        r2 = self.client.post(REQUEST_URL, {"email": "ghost@example.com"}, format="json")
        self.assertEqual(r1.status_code, r2.status_code)
        self.assertEqual(r1.data, r2.data)
        self.assertEqual(len(mail.outbox), 1)

    def test_no_email_for_inactive_user(self):
        user = self.create_user(is_active=False)
        self.client.post(REQUEST_URL, {"email": user.email}, format="json")
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_email_format(self):
        response = self.client.post(REQUEST_URL, {"email": "nope"}, format="json")
        self.assertEqual(response.status_code, 400)


class PasswordResetConfirmAPITests(BaseAPITestCase):
    def setUp(self):
        self.user = self.create_user()
        self.client.post(REQUEST_URL, {"email": self.user.email}, format="json")
        self.uid, self.token = extract_link_params(mail.outbox[-1])

    def confirm(self, **overrides):
        data = {
            "uid": self.uid,
            "token": self.token,
            "new_password": NEW_PASSWORD,
            "new_password_confirm": NEW_PASSWORD,
        }
        data.update(overrides)
        return self.client.post(CONFIRM_URL, data, format="json")

    def test_reset_success_and_login_with_new_password(self):
        response = self.confirm()
        self.assertEqual(response.status_code, 200, response.data)

        self.assertEqual(self.login(self.user.email, password=self.password).status_code, 401)
        self.assertEqual(self.login(self.user.email, password=NEW_PASSWORD).status_code, 200)

    def test_token_is_single_use(self):
        self.assertEqual(self.confirm().status_code, 200)
        self.assertEqual(self.confirm(new_password="Other-Pass-321", new_password_confirm="Other-Pass-321").status_code, 400)

    def test_existing_refresh_tokens_are_blacklisted(self):
        tokens = self.login(self.user.email).data
        # logging in changes last_login, which invalidates links issued before it,
        # so request a fresh reset link after the login.
        self.client.post(REQUEST_URL, {"email": self.user.email}, format="json")
        uid, token = extract_link_params(mail.outbox[-1])
        response = self.confirm(uid=uid, token=token)
        self.assertEqual(response.status_code, 200, response.data)
        response = self.client.post(REFRESH_URL, {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(response.status_code, 401)

    def test_invalid_token(self):
        response = self.confirm(token="bad-token")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.login(self.user.email, password=self.password).status_code, 200)

    def test_invalid_uid(self):
        self.assertEqual(self.confirm(uid="bad").status_code, 400)

    def test_password_mismatch(self):
        response = self.confirm(new_password_confirm="Different-123")
        self.assertEqual(response.status_code, 400)
        self.assertIn("new_password_confirm", response.data)

    def test_weak_password(self):
        response = self.confirm(new_password="12345678", new_password_confirm="12345678")
        self.assertEqual(response.status_code, 400)
        self.assertIn("non_field_errors", response.data)
        self.assertEqual(self.login(self.user.email, password=self.password).status_code, 200)

    def test_missing_fields(self):
        response = self.client.post(CONFIRM_URL, {}, format="json")
        self.assertEqual(response.status_code, 400)
