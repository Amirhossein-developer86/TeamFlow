from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from rest_framework.throttling import SimpleRateThrottle
from rest_framework_simplejwt.tokens import AccessToken

from .base import BaseAPITestCase


class LoginAPITests(BaseAPITestCase):
    def test_login_success_returns_tokens(self):
        user = self.create_user()
        response = self.login(user.email)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)

    def test_access_token_contains_email_claim(self):
        user = self.create_user()
        response = self.login(user.email)
        token = AccessToken(response.data["access"])
        self.assertEqual(token["email"], user.email)
        self.assertEqual(token["user_id"], str(user.pk))

    def test_login_updates_last_login(self):
        user = self.create_user()
        self.assertIsNone(user.last_login)
        self.login(user.email)
        user.refresh_from_db()
        self.assertIsNotNone(user.last_login)

    def test_login_is_case_insensitive_on_email(self):
        self.create_user(email="user@example.com")
        response = self.login("USER@Example.com")
        self.assertEqual(response.status_code, 200, response.data)

    def test_wrong_password(self):
        user = self.create_user()
        response = self.login(user.email, password="Wrong-Pass-999")
        self.assertEqual(response.status_code, 401)

    def test_unknown_email(self):
        response = self.login("ghost@example.com")
        self.assertEqual(response.status_code, 401)

    def test_inactive_user_cannot_login(self):
        user = self.create_user(is_active=False)
        response = self.login(user.email)
        self.assertEqual(response.status_code, 401)

    def test_unverified_user_gets_403(self):
        user = self.create_user(verified=False)
        response = self.login(user.email)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["detail"].code, "email_not_verified")
        self.assertNotIn("access", response.data)

    def test_wrong_password_for_unverified_user_is_still_401(self):
        user = self.create_user(verified=False)
        response = self.login(user.email, password="Wrong-Pass-999")
        self.assertEqual(response.status_code, 401)

    @override_settings(REQUIRE_EMAIL_VERIFICATION=False)
    def test_unverified_user_can_login_when_verification_not_required(self):
        user = self.create_user(verified=False)
        response = self.login(user.email)
        self.assertEqual(response.status_code, 200, response.data)

    def test_missing_fields(self):
        response = self.client.post("/api/v1/auth/login/", {}, format="json")
        self.assertEqual(response.status_code, 400)


class ThrottlingTests(BaseAPITestCase):
    """
    The rates of the settings are huge in the tests; here small ones are patched in.
    The counters live in the cache, so it is emptied before and after every test.
    """

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @staticmethod
    def rates(**rates):
        return mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, rates)

    def post(self, url, data=None, **extra):
        return self.client.post(url, data or {}, format="json", **extra)

    def wrong_login(self, **extra):
        return self.post(
            "/api/v1/auth/login/",
            {"email": "nobody@example.com", "password": "x"},
            **extra
        )

    # login
    def test_login_is_limited_per_address(self):
        with self.rates(login="3/min"):
            self.assertEqual(
                [self.wrong_login().status_code for _ in range(3)], [401, 401, 401]
            )
            response = self.wrong_login()
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)

    def test_the_right_password_is_throttled_too(self):
        user = self.create_user()
        with self.rates(login="2/min"):
            self.wrong_login()
            self.wrong_login()
            self.assertEqual(self.login(user.email).status_code, 429)

    def test_another_address_has_its_own_counter(self):
        with self.rates(login="2/min"):
            self.wrong_login(REMOTE_ADDR="10.0.0.1")
            self.wrong_login(REMOTE_ADDR="10.0.0.1")
            self.assertEqual(self.wrong_login(REMOTE_ADDR="10.0.0.1").status_code, 429)
            self.assertEqual(self.wrong_login(REMOTE_ADDR="10.0.0.2").status_code, 401)

    def test_a_faked_forwarded_for_header_does_not_dodge_the_limit(self):
        with self.rates(login="2/min"):
            self.wrong_login(HTTP_X_FORWARDED_FOR="1.1.1.1")
            self.wrong_login(HTTP_X_FORWARDED_FOR="2.2.2.2")
            self.assertEqual(
                self.wrong_login(HTTP_X_FORWARDED_FOR="3.3.3.3").status_code, 429
            )

    def test_refreshing_a_token_shares_the_login_counter(self):
        with self.rates(login="2/min"):
            self.wrong_login()
            self.wrong_login()
            self.assertEqual(
                self.post("/api/v1/auth/token/refresh/", {"refresh": "x"}).status_code,
                429,
            )

    def test_the_other_scopes_are_not_affected(self):
        with self.rates(login="1/min"):
            self.wrong_login()
            self.assertEqual(self.wrong_login().status_code, 429)
            self.assertEqual(
                self.post("/api/v1/auth/register/").status_code, 400
            )  # not 429

    # the other anonymous endpoints
    def test_register_is_limited(self):
        with self.rates(register="2/min"):
            self.assertEqual(self.post("/api/v1/auth/register/").status_code, 400)
            self.assertEqual(self.post("/api/v1/auth/register/").status_code, 400)
            self.assertEqual(self.post("/api/v1/auth/register/").status_code, 429)

    def test_password_reset_request_and_confirm_share_a_limit(self):
        with self.rates(password_reset="2/min"):
            self.post("/api/v1/auth/password-reset/", {"email": "a@example.com"})
            self.post("/api/v1/auth/password-reset/confirm/")
            self.assertEqual(
                self.post(
                    "/api/v1/auth/password-reset/", {"email": "a@example.com"}
                ).status_code,
                429,
            )

    def test_verification_endpoints_share_a_limit(self):
        with self.rates(email_verification="2/min"):
            self.post("/api/v1/auth/resend-verification/", {"email": "a@example.com"})
            self.post("/api/v1/auth/verify-email/")
            self.assertEqual(self.post("/api/v1/auth/verify-email/").status_code, 429)

    # general rates
    def test_anonymous_requests_have_a_general_limit(self):
        with self.rates(anon="2/min"):
            self.assertEqual(self.post("/api/v1/auth/logout/").status_code, 400)
            self.assertEqual(self.post("/api/v1/auth/logout/").status_code, 400)
            self.assertEqual(self.post("/api/v1/auth/logout/").status_code, 429)

    def test_a_user_has_a_limit_of_his_own(self):
        first, _ = self.authenticate(self.create_user("first@example.com"))
        with self.rates(user="3/min"):
            self.assertEqual(
                [self.client.get("/api/v1/auth/me/").status_code for _ in range(3)],
                [200, 200, 200],
            )
            self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 429)
            # somebody else, from the same address, is not affected
            self.authenticate(self.create_user("second@example.com"))
            self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 200)

    def test_the_throttled_answer_is_a_json_error(self):
        with self.rates(login="1/min"):
            self.wrong_login()
            response = self.wrong_login()
        self.assertEqual(response.status_code, 429)
        self.assertIn("detail", response.data)

    def test_the_rates_of_the_settings_are_what_the_documentation_says(self):
        from django.conf import settings

        # the tests raise the rates; the scopes that exist must all have a rate
        scopes = set(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"])
        self.assertEqual(
            scopes,
            {
                "anon",
                "user",
                "login",
                "register",
                "password_reset",
                "email_verification",
                "search",
                "upload",
                "dashboard",
            },
        )
        self.assertEqual(settings.REST_FRAMEWORK["NUM_PROXIES"], 0)


@override_settings(LOGIN_MAX_FAILURES=3, LOGIN_LOCKOUT_SECONDS=60)
class BruteForceProtectionTests(BaseAPITestCase):
    """Wrong passwords for one email lock that email, wherever the requests come from."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = self.create_user()

    def attempt(self, email="user@example.com", password="wrong-password", **extra):
        return self.client.post(
            "/api/v1/auth/login/", {"email": email, "password": password}, format="json", **extra
        )

    def test_the_account_is_locked_after_too_many_failures(self):
        for _ in range(3):
            self.assertEqual(self.attempt().status_code, 401)
        response = self.attempt()
        self.assertEqual(response.status_code, 429)
        self.assertIn("Too many failed login attempts", response.data["detail"])
        self.assertTrue(0 < int(response["Retry-After"]) <= 60)

    def test_the_right_password_is_refused_while_locked(self):
        for _ in range(3):
            self.attempt()
        self.assertEqual(self.attempt(password=self.password).status_code, 429)

    def test_below_the_limit_nothing_happens_and_a_success_resets_the_counter(self):
        for _ in range(2):
            self.assertEqual(self.attempt().status_code, 401)
        self.assertEqual(self.attempt(password=self.password).status_code, 200)
        for _ in range(2):  # the counter started again from zero
            self.assertEqual(self.attempt().status_code, 401)
        self.assertEqual(self.attempt(password=self.password).status_code, 200)

    def test_the_lock_is_per_account(self):
        self.create_user("other@example.com")
        for _ in range(3):
            self.attempt()
        self.assertEqual(self.attempt().status_code, 429)
        self.assertEqual(self.attempt("other@example.com", self.password).status_code, 200)

    def test_it_does_not_matter_from_which_address_the_attempts_come(self):
        for i in range(3):
            self.attempt(REMOTE_ADDR=f"10.0.0.{i + 1}")
        self.assertEqual(self.attempt(REMOTE_ADDR="10.0.0.99").status_code, 429)

    def test_unknown_emails_are_locked_too(self):
        # the answer must not tell whether an account exists
        for _ in range(3):
            self.assertEqual(self.attempt("nobody@example.com").status_code, 401)
        self.assertEqual(self.attempt("nobody@example.com").status_code, 429)

    def test_the_email_is_compared_without_case_and_spaces(self):
        for email in ("User@Example.com", " user@example.com ", "USER@EXAMPLE.COM"):
            self.assertEqual(self.attempt(email).status_code, 401)
        self.assertEqual(self.attempt("user@example.com", self.password).status_code, 429)

    def test_the_lock_ends(self):
        import time

        for _ in range(3):
            self.attempt()
        self.assertEqual(self.attempt(password=self.password).status_code, 429)
        with mock.patch("time.time", return_value=time.time() + 61):
            self.assertEqual(self.attempt(password=self.password).status_code, 200)

    def test_only_a_hash_of_the_email_is_stored(self):
        from apps.accounts.utils import _login_key

        self.assertNotIn("user@example.com", _login_key("fail", "user@example.com"))
        self.assertEqual(_login_key("fail", "User@Example.com "), _login_key("fail", "user@example.com"))
