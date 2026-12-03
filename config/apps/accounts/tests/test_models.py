from django.db import IntegrityError
from django.test import TestCase

from apps.accounts.models import User


class UserManagerTests(TestCase):
    def test_create_user_normalizes_email_and_hashes_password(self):
        user = User.objects.create_user(email="Test@EXAMPLE.com", password="Str0ng-Pass-123")
        self.assertEqual(user.email, "test@example.com")
        self.assertNotEqual(user.password, "Str0ng-Pass-123")
        self.assertTrue(user.check_password("Str0ng-Pass-123"))

    def test_create_user_defaults(self):
        user = User.objects.create_user(email="a@example.com", password="Str0ng-Pass-123")
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_email_verified)

    def test_create_user_without_email_raises(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(email="", password="Str0ng-Pass-123")

    def test_create_superuser(self):
        admin = User.objects.create_superuser(email="admin@example.com", password="Str0ng-Pass-123")
        self.assertTrue(admin.is_staff)
        self.assertTrue(admin.is_superuser)
        self.assertTrue(admin.is_email_verified)

    def test_create_superuser_requires_staff_and_superuser_flags(self):
        with self.assertRaises(ValueError):
            User.objects.create_superuser("a@example.com", "pw", is_staff=False)
        with self.assertRaises(ValueError):
            User.objects.create_superuser("b@example.com", "pw", is_superuser=False)


class UserModelTests(TestCase):
    def test_login_field_is_email_and_no_username(self):
        self.assertEqual(User.USERNAME_FIELD, "email")
        self.assertIsNone(User.username)

    def test_email_must_be_unique(self):
        User.objects.create_user(email="dup@example.com", password="Str0ng-Pass-123")
        with self.assertRaises(IntegrityError):
            User.objects.create_user(email="dup@example.com", password="Str0ng-Pass-123")

    def test_str_is_email(self):
        user = User.objects.create_user(email="s@example.com", password="Str0ng-Pass-123")
        self.assertEqual(str(user), "s@example.com")
