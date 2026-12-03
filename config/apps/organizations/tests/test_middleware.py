import json
import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path

from apps.organizations.middleware import (
    REQUEST_ID_HEADER,
    RequestContextFilter,
    RequestLogMiddleware,
    SecurityHeadersMiddleware,
    TenantMiddleware,
    get_request_id,
    get_tenant_meta_key,
    resolve_organization,
)
from apps.organizations.models import Organization


class TenantMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.org = Organization.objects.create(name="Acme")
        self.middleware = TenantMiddleware(lambda request: HttpResponse("ok"))

    def run_middleware(self, **meta):
        request = self.factory.get("/", **meta)
        response = self.middleware(request)
        self.assertEqual(response.status_code, 200)  # the middleware never blocks
        return request

    def test_no_header_means_no_tenant(self):
        request = self.run_middleware()
        self.assertIsNone(request.organization)
        self.assertIsNone(request.tenant_identifier)

    def test_tenant_by_id(self):
        request = self.run_middleware(HTTP_X_ORGANIZATION=str(self.org.pk))
        self.assertEqual(request.organization, self.org)
        self.assertEqual(request.tenant_identifier, str(self.org.pk))

    def test_tenant_by_slug(self):
        request = self.run_middleware(HTTP_X_ORGANIZATION=self.org.slug)
        self.assertEqual(request.organization, self.org)

    def test_header_value_is_stripped(self):
        request = self.run_middleware(HTTP_X_ORGANIZATION=f"  {self.org.slug} ")
        self.assertEqual(request.organization, self.org)

    def test_unknown_id_gives_no_tenant(self):
        request = self.run_middleware(HTTP_X_ORGANIZATION="999999")
        self.assertIsNone(request.organization)
        self.assertEqual(request.tenant_identifier, "999999")

    def test_unknown_slug_gives_no_tenant(self):
        request = self.run_middleware(HTTP_X_ORGANIZATION="does-not-exist")
        self.assertIsNone(request.organization)

    def test_huge_number_gives_no_tenant(self):
        request = self.run_middleware(HTTP_X_ORGANIZATION="9" * 40)
        self.assertIsNone(request.organization)

    def test_inactive_organization_is_not_a_tenant(self):
        self.org.is_active = False
        self.org.save()
        request = self.run_middleware(HTTP_X_ORGANIZATION=str(self.org.pk))
        self.assertIsNone(request.organization)

    def test_empty_header_gives_no_tenant(self):
        request = self.run_middleware(HTTP_X_ORGANIZATION="   ")
        self.assertIsNone(request.organization)
        self.assertIsNone(request.tenant_identifier)

    @override_settings(TENANT_HEADER="X-Tenant")
    def test_header_name_is_configurable(self):
        self.assertEqual(get_tenant_meta_key(), "HTTP_X_TENANT")
        request = self.run_middleware(HTTP_X_TENANT=str(self.org.pk))
        self.assertEqual(request.organization, self.org)
        # the default header is ignored once another one is configured
        request = self.run_middleware(HTTP_X_ORGANIZATION=str(self.org.pk))
        self.assertIsNone(request.organization)

    def test_each_request_gets_its_own_tenant(self):
        other = Organization.objects.create(name="Other")
        first = self.run_middleware(HTTP_X_ORGANIZATION=str(self.org.pk))
        second = self.run_middleware(HTTP_X_ORGANIZATION=str(other.pk))
        self.assertEqual(first.organization, self.org)
        self.assertEqual(second.organization, other)


class ResolveOrganizationTests(TestCase):
    def test_empty_identifier(self):
        self.assertIsNone(resolve_organization(""))
        self.assertIsNone(resolve_organization(None))

    def test_numeric_identifier_is_an_id_not_a_slug(self):
        org = Organization.objects.create(name="Acme")
        self.assertEqual(resolve_organization(str(org.pk)), org)


ALLOWED_ORIGIN = "https://app.example.com"
EVIL_ORIGIN = "https://evil.example.org"
API_URL = (
    "/api/v1/auth/me/"  # answers 401 without a token: enough to look at the headers
)


@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
class CorsTests(TestCase):
    """Only the frontends of CORS_ALLOWED_ORIGINS may use the API from a browser."""

    def preflight(self, origin, url="/api/v1/tasks/"):
        return self.client.options(
            url,
            HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization,content-type,x-organization",
        )

    def test_an_allowed_origin_gets_the_cors_headers(self):
        response = self.client.get(API_URL, HTTP_ORIGIN=ALLOWED_ORIGIN)
        self.assertEqual(response.status_code, 401)  # CORS headers are also on errors
        self.assertEqual(response["Access-Control-Allow-Origin"], ALLOWED_ORIGIN)
        self.assertIn("origin", response["Vary"].lower())

    def test_another_origin_gets_nothing(self):
        response = self.client.get(API_URL, HTTP_ORIGIN=EVIL_ORIGIN)
        self.assertNotIn("Access-Control-Allow-Origin", response)

    def test_credentials_are_not_allowed(self):
        response = self.client.get(API_URL, HTTP_ORIGIN=ALLOWED_ORIGIN)
        self.assertNotIn("Access-Control-Allow-Credentials", response)

    def test_preflight_of_an_allowed_origin(self):
        response = self.preflight(ALLOWED_ORIGIN)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Access-Control-Allow-Origin"], ALLOWED_ORIGIN)
        allowed_headers = response["Access-Control-Allow-Headers"].lower()
        for header in ("authorization", "content-type", "x-organization"):
            self.assertIn(header, allowed_headers)
        for method in ("GET", "POST", "PATCH", "DELETE"):
            self.assertIn(method, response["Access-Control-Allow-Methods"])
        self.assertEqual(response["Access-Control-Max-Age"], "600")

    def test_preflight_of_another_origin_is_not_approved(self):
        response = self.preflight(EVIL_ORIGIN)
        self.assertNotIn("Access-Control-Allow-Origin", response)
        self.assertNotIn("Access-Control-Allow-Headers", response)

    def test_the_frontend_may_read_retry_after_and_the_download_name(self):
        response = self.client.get(API_URL, HTTP_ORIGIN=ALLOWED_ORIGIN)
        exposed = response["Access-Control-Expose-Headers"]
        self.assertIn("Retry-After", exposed)
        self.assertIn("Content-Disposition", exposed)

    def test_the_admin_site_is_not_a_cors_resource(self):
        response = self.client.get("/admin/login/", HTTP_ORIGIN=ALLOWED_ORIGIN)
        self.assertNotIn("Access-Control-Allow-Origin", response)

    def test_cors_middleware_runs_first_and_the_header_of_the_tenant_is_allowed(self):
        from django.conf import settings

        self.assertEqual(
            settings.MIDDLEWARE[0], "corsheaders.middleware.CorsMiddleware"
        )
        self.assertIn(settings.TENANT_HEADER.lower(), settings.CORS_ALLOW_HEADERS)


class SecureHeadersTests(TestCase):
    def test_the_headers_of_django_settings(self):
        response = self.client.get(API_URL)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        self.assertEqual(response["Cross-Origin-Opener-Policy"], "same-origin")

    def test_the_headers_of_our_middleware_on_the_api(self):
        response = self.client.get(API_URL)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertIn("camera=()", response["Permissions-Policy"])
        self.assertEqual(
            response["Content-Security-Policy"],
            "default-src 'none'; frame-ancestors 'none'",
        )

    @override_settings(DEBUG=True)
    def test_no_csp_in_debug_so_the_browsable_api_keeps_working(self):
        response = self.client.get(API_URL)
        self.assertNotIn("Content-Security-Policy", response)
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_pages_outside_the_api_get_only_the_permissions_policy(self):
        response = self.client.get("/admin/login/")
        self.assertIn("Permissions-Policy", response)
        self.assertNotIn("Content-Security-Policy", response)

    def test_a_view_keeps_the_value_it_chose(self):
        def view(request):
            response = HttpResponse("x")
            response["Cache-Control"] = "private, max-age=60"
            return response

        request = RequestFactory().get("/api/v1/anything/")
        response = SecurityHeadersMiddleware(view)(request)
        self.assertEqual(response["Cache-Control"], "private, max-age=60")
        self.assertIn("Permissions-Policy", response)

    def test_production_settings_are_wired_but_off_in_the_tests(self):
        from django.conf import settings

        self.assertFalse(settings.SESSION_COOKIE_SAMESITE == "None")
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertEqual(settings.SECURE_HSTS_SECONDS, 0)  # the tests run without HTTPS
        self.assertFalse(settings.SECURE_SSL_REDIRECT)


# ---------------------------------------------------------------------------
# Request log and error log (section 12)
# ---------------------------------------------------------------------------


def ok_view(request):
    return HttpResponse("ok")


def boom_view(request):
    raise RuntimeError("secret detail of the bug")


# This module is also the URLconf of the tests below that go through the whole middleware stack.
urlpatterns = [
    path("api/ok/", ok_view),
    path("api/boom/", boom_view),
    path("boom/", boom_view),  # outside /api/
]


class RequestLogTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def run_middleware(self, path="/api/v1/x/", status=200, view=None, **meta):
        request = self.factory.get(path, **meta)
        middleware = RequestLogMiddleware(
            view or (lambda request: HttpResponse("x", status=status))
        )
        with self.assertLogs("request", level="INFO") as logs:
            response = middleware(request)
        return request, response, logs

    def test_one_line_per_request(self):
        _, _, logs = self.run_middleware()
        self.assertEqual(len(logs.records), 1)
        record = logs.records[0]
        message = record.getMessage()
        self.assertTrue(message.startswith("GET /api/v1/x/ 200 "), message)
        self.assertIn("user=- org=- ip=127.0.0.1", message)
        self.assertEqual((record.http_method, record.http_status), ("GET", 200))
        self.assertEqual((record.user_id, record.organization_id), ("-", "-"))
        self.assertGreaterEqual(record.http_duration_ms, 0)

    def test_the_user_and_the_organization_are_logged(self):
        user = get_user_model().objects.create_user(email="a@acme.com", password="x")
        organization = Organization.objects.create(name="Acme")
        request = self.factory.get("/api/v1/tasks/")
        request.user = user

        def view(request):
            request.organization = organization  # what TenantMiddleware does
            return HttpResponse("x")

        with self.assertLogs("request", level="INFO") as logs:
            RequestLogMiddleware(view)(request)
        self.assertIn(
            f"user={user.pk} org={organization.pk}", logs.records[0].getMessage()
        )

    def test_an_anonymous_user_is_a_dash(self):
        request = self.factory.get("/api/v1/tasks/")
        request.user = AnonymousUser()
        with self.assertLogs("request", level="INFO") as logs:
            RequestLogMiddleware(lambda r: HttpResponse("x"))(request)
        self.assertIn("user=- ", logs.records[0].getMessage())

    def test_the_level_follows_the_status(self):
        for status, level in (
            (200, "INFO"),
            (302, "INFO"),
            (404, "WARNING"),
            (429, "WARNING"),
            (500, "ERROR"),
        ):
            with self.subTest(status=status):
                _, _, logs = self.run_middleware(status=status)
                self.assertEqual(logs.records[0].levelname, level)

    def test_the_query_string_is_never_logged(self):
        _, _, logs = self.run_middleware("/api/v1/search/?q=secret&token=abc123")
        output = "\n".join(logs.output)
        self.assertNotIn("secret", output)
        self.assertNotIn("abc123", output)
        self.assertIn("/api/v1/search/ 200", output)

    def test_a_path_cannot_break_a_line_of_the_log(self):
        _, _, logs = self.run_middleware("/api/v1/a%0AINFO fake line")
        self.assertNotIn("\n", logs.records[0].getMessage())

    def test_the_forwarded_header_is_ignored_without_a_proxy(self):
        _, _, logs = self.run_middleware(HTTP_X_FORWARDED_FOR="6.6.6.6")
        self.assertEqual(logs.records[0].client_ip, "127.0.0.1")

    def test_the_forwarded_header_counts_behind_a_proxy(self):
        from django.conf import settings

        with override_settings(
            REST_FRAMEWORK={**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}
        ):
            _, _, logs = self.run_middleware(HTTP_X_FORWARDED_FOR="9.9.9.9")
        self.assertEqual(logs.records[0].client_ip, "9.9.9.9")

    # -- request id ------------------------------------------------------------------------

    def test_every_answer_carries_a_request_id(self):
        request, response, _ = self.run_middleware()
        self.assertEqual(response[REQUEST_ID_HEADER], request.request_id)
        self.assertEqual(len(request.request_id), 32)

    def test_a_harmless_id_of_the_client_is_kept(self):
        _, response, _ = self.run_middleware(HTTP_X_REQUEST_ID="req-1234.abcd")
        self.assertEqual(response[REQUEST_ID_HEADER], "req-1234.abcd")

    def test_a_harmful_or_too_short_id_is_replaced(self):
        for value in ("short", "has spaces in it", "x" * 65, "line\nbreak-1234"):
            with self.subTest(value=value):
                _, response, _ = self.run_middleware(HTTP_X_REQUEST_ID=value)
                self.assertNotEqual(response[REQUEST_ID_HEADER], value)
                self.assertEqual(len(response[REQUEST_ID_HEADER]), 32)

    def test_the_id_is_known_during_the_request_and_forgotten_after_it(self):
        seen = {}

        def view(request):
            seen["id"] = get_request_id()
            record = logging.LogRecord("x", logging.INFO, __file__, 1, "m", None, None)
            RequestContextFilter().filter(record)
            seen["record"] = record.request_id
            return HttpResponse("x")

        request, _, _ = self.run_middleware(view=view)
        self.assertEqual(seen["id"], request.request_id)
        self.assertEqual(seen["record"], request.request_id)

        self.assertIsNone(get_request_id())
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "m", None, None)
        RequestContextFilter().filter(record)
        self.assertEqual(record.request_id, "-")  # outside a request (Celery, shell)


class ErrorLogTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = RequestLogMiddleware(lambda request: HttpResponse("x"))

    def test_an_unhandled_exception_is_logged_and_answered_as_json(self):
        request = self.factory.get("/api/v1/x/")
        request.request_id = "req-12345678"
        with self.assertLogs("error", level="ERROR") as logs:
            response = self.middleware.process_exception(request, RuntimeError("boom"))

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            json.loads(response.content),
            {"detail": "Internal server error.", "request_id": "req-12345678"},
        )
        self.assertNotIn(
            b"boom", response.content
        )  # the detail of the bug stays in the log
        record = logs.records[0]
        self.assertIn("Unhandled RuntimeError on GET /api/v1/x/", record.getMessage())
        self.assertIs(record.exc_info[0], RuntimeError)  # the traceback is in the log

    def test_pages_outside_the_api_are_left_to_django(self):
        request = self.factory.get("/admin/x/")
        with self.assertNoLogs("error", level="ERROR"):
            self.assertIsNone(
                self.middleware.process_exception(request, RuntimeError("boom"))
            )

    def test_exceptions_that_django_answers_with_a_4xx_are_not_errors(self):
        request = self.factory.get("/api/v1/x/")
        with self.assertNoLogs("error", level="ERROR"):
            for exception in (Http404(), PermissionDenied()):
                self.assertIsNone(self.middleware.process_exception(request, exception))


@override_settings(ROOT_URLCONF=__name__, CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
class RequestAndErrorLogThroughTheWholeStackTests(TestCase):
    def test_a_normal_request_is_logged_and_gets_an_id(self):
        with self.assertLogs("request", level="INFO") as logs:
            response = self.client.get("/api/ok/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response[REQUEST_ID_HEADER]), 32)
        self.assertIn("GET /api/ok/ 200", logs.records[0].getMessage())

    def test_a_bug_in_the_api_is_a_json_500_with_the_id_of_the_log(self):
        with self.assertLogs("error", level="ERROR") as errors, self.assertLogs(
            "request", level="ERROR"
        ) as requests:
            response = self.client.get("/api/boom/", HTTP_ORIGIN=ALLOWED_ORIGIN)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response["Content-Type"], "application/json")
        body = response.json()
        self.assertEqual(body["request_id"], response[REQUEST_ID_HEADER])
        self.assertNotIn("secret detail", response.content.decode())
        self.assertIn("RuntimeError", errors.records[0].getMessage())
        self.assertIn("GET /api/boom/ 500", requests.records[0].getMessage())
        # the frontend (another origin) can read the answer and the id
        self.assertEqual(response["Access-Control-Allow-Origin"], ALLOWED_ORIGIN)

    def test_a_bug_outside_the_api_is_not_changed(self):
        with self.assertLogs("django.request", level="ERROR"):
            with self.assertRaises(RuntimeError):
                self.client.get("/boom/")


class LoggingSettingsTests(TestCase):
    def test_the_loggers_and_the_request_id_are_configured(self):
        from django.conf import settings

        config = settings.LOGGING
        self.assertIn("request", config["loggers"])
        self.assertIn("error", config["loggers"])
        self.assertIn("audit", config["loggers"])
        self.assertIn("request_context", config["handlers"]["console"]["filters"])
        self.assertIn("{request_id}", config["formatters"]["verbose"]["format"])

    def test_the_middleware_runs_right_after_cors(self):
        from django.conf import settings

        self.assertEqual(
            settings.MIDDLEWARE[1], "apps.organizations.middleware.RequestLogMiddleware"
        )

    @override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
    def test_the_frontend_may_read_the_request_id(self):
        response = self.client.get(API_URL, HTTP_ORIGIN=ALLOWED_ORIGIN)
        self.assertIn(REQUEST_ID_HEADER, response["Access-Control-Expose-Headers"])
