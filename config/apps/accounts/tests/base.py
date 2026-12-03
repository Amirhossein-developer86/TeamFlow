import re

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from config.celery import app as celery_app

# Always run Celery tasks inline in tests (no Redis / worker needed).
celery_app.conf.task_always_eager = True
celery_app.conf.task_eager_propagates = True

User = get_user_model()

FAST_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
DEFAULT_PASSWORD = "Str0ng-Pass-123"


def extract_link_params(message):
    """Return (uid, token) from the link inside an email message."""
    match = re.search(r"uid=([^&\s]+)&token=([^&\s]+)", message.body)
    assert match, f"No uid/token link found in email body:\n{message.body}"
    return match.group(1), match.group(2)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class BaseAPITestCase(APITestCase):
    """Base class for accounts tests: fast password hashing + user helper."""

    password = DEFAULT_PASSWORD

    def create_user(self, email="user@example.com", verified=True, **extra):
        return User.objects.create_user(
            email=email, password=self.password, is_email_verified=verified, **extra
        )

    def login(self, email="user@example.com", password=None):
        response = self.client.post(
            "/api/v1/auth/login/",
            {"email": email, "password": password or self.password},
            format="json",
        )
        return response

    def authenticate(self, user=None):
        """Log in and attach the access token to the test client."""
        user = user or self.create_user()
        response = self.login(user.email)
        self.assertEqual(response.status_code, 200, response.data)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        return user, response.data
