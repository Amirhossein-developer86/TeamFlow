from django.test import TestCase
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.accounts.utils import (
    blacklist_user_tokens,
    email_verification_token_generator,
    encode_uid,
    get_user_from_uid,
    password_reset_token_generator,
)


class UidTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="u@example.com", password="Str0ng-Pass-123")

    def test_roundtrip(self):
        self.assertEqual(get_user_from_uid(encode_uid(self.user)), self.user)

    def test_invalid_uid_returns_none(self):
        self.assertIsNone(get_user_from_uid("not-a-valid-uid"))
        self.assertIsNone(get_user_from_uid(encode_uid(User(pk=999999))))


class VerificationTokenTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="u@example.com", password="Str0ng-Pass-123")

    def test_valid_token(self):
        token = email_verification_token_generator.make_token(self.user)
        self.assertTrue(email_verification_token_generator.check_token(self.user, token))

    def test_token_invalid_after_verification(self):
        token = email_verification_token_generator.make_token(self.user)
        self.user.is_email_verified = True
        self.user.save()
        self.assertFalse(email_verification_token_generator.check_token(self.user, token))

    def test_token_invalid_after_email_change(self):
        token = email_verification_token_generator.make_token(self.user)
        self.user.email = "other@example.com"
        self.user.save()
        self.assertFalse(email_verification_token_generator.check_token(self.user, token))

    def test_verification_and_reset_tokens_are_not_interchangeable(self):
        token = email_verification_token_generator.make_token(self.user)
        self.assertFalse(password_reset_token_generator.check_token(self.user, token))


class PasswordResetTokenTests(TestCase):
    def test_token_invalid_after_password_change(self):
        user = User.objects.create_user(email="u@example.com", password="Str0ng-Pass-123")
        token = password_reset_token_generator.make_token(user)
        user.set_password("An0ther-Pass-456")
        user.save()
        self.assertFalse(password_reset_token_generator.check_token(user, token))


class BlacklistUserTokensTests(TestCase):
    def test_blacklists_all_outstanding_tokens_of_user(self):
        user = User.objects.create_user(email="u@example.com", password="Str0ng-Pass-123")
        other = User.objects.create_user(email="o@example.com", password="Str0ng-Pass-123")
        RefreshToken.for_user(user)
        RefreshToken.for_user(user)
        RefreshToken.for_user(other)

        blacklist_user_tokens(user)

        self.assertEqual(BlacklistedToken.objects.count(), 2)
        self.assertEqual(BlacklistedToken.objects.filter(token__user=other).count(), 0)
