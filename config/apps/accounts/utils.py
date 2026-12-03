import hashlib
import logging
import math
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import PasswordResetTokenGenerator, default_token_generator
from django.core.cache import cache
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework.exceptions import Throttled

logger = logging.getLogger(__name__)

User = get_user_model()


class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    """
    Token for email verification.

    The hash includes the email and the verified flag, so the token stops
    working as soon as the email is verified or changed. Expiry follows
    settings.PASSWORD_RESET_TIMEOUT.
    """

    key_salt = "apps.accounts.utils.EmailVerificationTokenGenerator"

    def _make_hash_value(self, user, timestamp):
        return f"{user.pk}{user.email}{user.is_email_verified}{timestamp}"


email_verification_token_generator = EmailVerificationTokenGenerator()
password_reset_token_generator = default_token_generator


def encode_uid(user):
    return urlsafe_base64_encode(force_bytes(user.pk))


def get_user_from_uid(uid):
    """Return the user for an encoded uid, or None if it is invalid."""
    try:
        pk = force_str(urlsafe_base64_decode(uid))
        return User.objects.get(pk=pk)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        return None


def build_token_payload(user, generator):
    return {"uid": encode_uid(user), "token": generator.make_token(user)}


def blacklist_user_tokens(user):
    """Blacklist every outstanding refresh token of the user (e.g. after a password reset)."""
    from rest_framework_simplejwt.token_blacklist.models import (
        BlacklistedToken,
        OutstandingToken,
    )

    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)


# ---------------------------------------------------------------------------
# Brute force protection of the login
#
# The throttle of the login limits the requests of one *address*; this limits the
# attempts against one *account*, wherever they come from. After
# `settings.LOGIN_MAX_FAILURES` wrong passwords for an email, the login of that email is
# locked for `settings.LOGIN_LOCKOUT_SECONDS` (HTTP 429 + `Retry-After`), even for the
# right password. It counts unknown emails too, so the answer never tells whether an
# account exists. A successful login clears the counter. The counters live in the cache
# (Redis in Docker), shared by every web process; only a hash of the email is stored.
# ---------------------------------------------------------------------------


def _login_key(kind, email):
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]
    return f"login-{kind}:{digest}"


def check_login_lock(email):
    """Raise `Throttled` (429) if the login of this email is locked."""
    until = cache.get(_login_key("lock", email))
    if until is None:
        return
    wait = math.ceil(until - time.time())
    if wait <= 0:
        return
    raise Throttled(
        wait=wait, detail=f"Too many failed login attempts. Try again in {wait} seconds."
    )


def register_login_failure(email):
    """Count a wrong password; lock the login when the limit is reached."""
    seconds = settings.LOGIN_LOCKOUT_SECONDS
    key = _login_key("fail", email)
    cache.add(key, 0, seconds)  # the window starts with the first failure
    try:
        failures = cache.incr(key)
    except ValueError:  # the counter expired between the two calls
        cache.set(key, 1, seconds)
        failures = 1
    if failures >= settings.LOGIN_MAX_FAILURES:
        cache.set(_login_key("lock", email), time.time() + seconds, seconds)
        cache.delete(key)
        logger.warning("Login locked for %s seconds after %s failed attempts (%s)", seconds, failures, key)


def reset_login_failures(email):
    cache.delete(_login_key("fail", email))
