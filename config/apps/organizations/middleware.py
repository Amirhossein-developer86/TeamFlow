import contextvars
import logging
import re
import time
import uuid

from django.conf import settings
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404, JsonResponse
from rest_framework.throttling import BaseThrottle

DEFAULT_TENANT_HEADER = "X-Organization"

# Longest digit string that still fits in a BigAutoField (9223372036854775807).
_MAX_ID_DIGITS = 18


def get_tenant_header_name():
    return getattr(settings, "TENANT_HEADER", DEFAULT_TENANT_HEADER)


def get_tenant_meta_key():
    """`X-Organization` -> `HTTP_X_ORGANIZATION` (how Django exposes headers)."""
    return "HTTP_" + get_tenant_header_name().upper().replace("-", "_")


def resolve_organization(identifier):
    """Find an active organization by numeric id or by slug. Returns None if unknown."""
    # Imported here, not at the top: the logging filter of this module is loaded while the
    # settings are read, before the models are ready.
    from .models import Organization

    if not identifier:
        return None
    organizations = Organization.objects.filter(is_active=True)
    if identifier.isdigit():
        if len(identifier) > _MAX_ID_DIGITS:
            return None
        return organizations.filter(pk=int(identifier)).first()
    return organizations.filter(slug=identifier).first()


class SecurityHeadersMiddleware:
    """
    Security headers that Django has no setting for (the others: `SECURE_*` in the settings).

    * every answer: `Permissions-Policy` (no camera, microphone, location, payment),
    * answers of the API (`/api/`): `Cache-Control: no-store` (tokens and tenant data are
      never kept by a cache) and, unless DEBUG, a Content-Security-Policy that forbids
      everything: JSON and downloads are never pages (in DEBUG the browsable API of DRF
      needs its own styles).

    `setdefault`: a view that chose its own value (the download endpoint) keeps it.
    """

    API_PREFIX = "/api/"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if request.path.startswith(self.API_PREFIX):
            response.setdefault("Cache-Control", "no-store")
            if not settings.DEBUG:
                response.setdefault(
                    "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
                )
        return response


class TenantMiddleware:
    """
    Detects the tenant (organization) of every request from the tenant header
    (`X-Organization` by default; value = organization id or slug).

    It adds two attributes to the request:

    * ``request.tenant_identifier`` - the raw header value (or None)
    * ``request.organization``      - the matching active Organization (or None)

    The middleware only *detects* the tenant. It never trusts it: whether the
    authenticated user really belongs to that organization is checked by the
    permission classes in ``permissions.py`` (JWT authentication happens inside
    DRF, after the middleware has run, so the user is not known here).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        identifier = request.META.get(get_tenant_meta_key(), "").strip()
        request.tenant_identifier = identifier or None
        request.organization = resolve_organization(identifier)
        return self.get_response(request)
    

# ---------------------------------------------------------------------------
# Request log and error log (section 12)
#
# Three logs, one thread: every line of the request log, of the error log, of the audit
# log (apps/audits/signals.py) and of the code of the project carries the same
# `request_id` (the `[...]` of the formatter in settings.LOGGING, "-" outside a request),
# so everything that happened during one request is found with one search. The id is
# also sent back in the `X-Request-ID` header, so a user can quote it in a bug report.
# ---------------------------------------------------------------------------

REQUEST_ID_HEADER = "X-Request-ID"

# A request id sent by a client (or by nginx) is kept only if it is harmless to log.
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._-]{8,64}")
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")

_current_request_id = contextvars.ContextVar("request_id", default=None)

request_logger = logging.getLogger("request")
error_logger = logging.getLogger("error")

# Exceptions that Django itself turns into a 4xx answer: they are not errors of the server.
_NOT_SERVER_ERRORS = (Http404, PermissionDenied, SuspiciousOperation, BadRequest)


def get_request_id():
    """The id of the request being handled (None outside a request)."""
    return _current_request_id.get()


def _clean(value, limit=200):
    """Text that comes from the client, safe for one line of a log (no line breaks)."""
    return _CONTROL_CHARACTERS.sub("?", str(value))[:limit]


class RequestContextFilter(logging.Filter):
    """Adds `record.request_id` to every log record (used by the formatter in settings.LOGGING)."""

    def filter(self, record):
        record.request_id = get_request_id() or "-"
        return True


class RequestLogMiddleware:
    """
    *Request log*: one line per request, written when the answer is ready:

        GET /api/v1/tasks/ 200 12.3ms user=5 org=2 ip=203.0.113.7

    (level INFO, WARNING for 4xx, ERROR for 5xx; logger `request`). It never logs the query
    string, the headers or the body: they can hold passwords, tokens or private text. `user`
    is the user id of the JWT (DRF puts it on the request), `org` the organization named by
    the tenant header, `ip` is found like the throttling does (`NUM_PROXIES`).

    *Error log*: an exception that nobody handled inside the API (a bug) is written to the
    logger `error` with the whole traceback and who/what/where, and the client gets a JSON
    answer (500 + the `request_id`) instead of an HTML page. Django does the same for the
    pages outside `/api/`, so those are left alone (`django.request` logs them).
    Errors that are meant for the client (400, 401, 403, 404, 429 ...) are normal
    answers, they only show up in the request log.

    It sits right after the CORS middleware, so the answers it creates have CORS headers too.
    """

    API_PREFIX = "/api/"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.META.get("HTTP_X_REQUEST_ID", "")
        request_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else uuid.uuid4().hex
        request.request_id = request_id
        token = _current_request_id.set(request_id)
        started = time.perf_counter()
        try:
            response = self.get_response(request)
            response[REQUEST_ID_HEADER] = request_id
            self._log_request(request, response.status_code, started)
            return response
        finally:
            _current_request_id.reset(token)

    def process_exception(self, request, exception):
        if isinstance(exception, _NOT_SERVER_ERRORS) or not request.path.startswith(
            self.API_PREFIX
        ):
            return None
        user, organization, ip = self._who(request)
        error_logger.error(
            "Unhandled %s on %s %s user=%s org=%s ip=%s",
            type(exception).__name__,
            request.method,
            _clean(request.path),
            user,
            organization,
            ip,
            exc_info=exception,
        )
        return JsonResponse(
            {"detail": "Internal server error.", "request_id": getattr(request, "request_id", None)},
            status=500,
        )

    @staticmethod
    def _who(request):
        """(user id, organization id, ip address) as text for a log line; "-" when unknown."""
        user = getattr(request, "user", None)
        user_id = user.pk if getattr(user, "is_authenticated", False) else "-"
        organization = getattr(request, "organization", None)
        organization_id = organization.pk if organization is not None else "-"
        return user_id, organization_id, _clean(BaseThrottle().get_ident(request), 64)

    def _log_request(self, request, status_code, started):
        duration_ms = (time.perf_counter() - started) * 1000
        user, organization, ip = self._who(request)
        if status_code >= 500:
            level = logging.ERROR
        elif status_code >= 400:
            level = logging.WARNING
        else:
            level = logging.INFO
        request_logger.log(
            level,
            "%s %s %s %.1fms user=%s org=%s ip=%s",
            request.method,
            _clean(request.path),
            status_code,
            duration_ms,
            user,
            organization,
            ip,
            # the same values as fields, for a handler that writes JSON
            extra={
                "http_method": request.method,
                "http_status": status_code,
                "http_duration_ms": round(duration_ms, 1),
                "user_id": user,
                "organization_id": organization,
                "client_ip": ip,
            },
        )
