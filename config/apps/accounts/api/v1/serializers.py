from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.utils import (
    check_login_lock,
    email_verification_token_generator,
    get_user_from_uid,
    password_reset_token_generator,
    register_login_failure,
    reset_login_failures,
)

User = get_user_model()

INVALID_LINK_MESSAGE = "The link is invalid or has expired."


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "first_name",
            "last_name",
            "is_email_verified",
            "date_joined",
        )
        read_only_fields = ("id", "email", "is_email_verified", "date_joined")


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    password_confirm = serializers.CharField(
        write_only=True, style={"input_type": "password"}
    )

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "first_name",
            "last_name",
            "password",
            "password_confirm",
        )
        read_only_fields = ("id",)
        # uniqueness is checked in validate_email (case-insensitive)
        extra_kwargs = {"email": {"validators": []}}

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError(
                {"password_confirm": "Passwords do not match."}
            )
        candidate = User(
            email=attrs["email"],
            first_name=attrs.get("first_name", ""),
            last_name=attrs.get("last_name", ""),
        )
        validate_password(attrs["password"], user=candidate)
        return attrs

    def create(self, validated_data):
        validated_data.pop("password_confirm")
        password = validated_data.pop("password")
        return User.objects.create_user(password=password, **validated_data)


class LoginSerializer(TokenObtainPairSerializer):
    """Login with email + password; returns access and refresh tokens."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["email"] = user.email
        return token

    def validate(self, attrs):
        email = attrs[self.username_field] = attrs[self.username_field].strip().lower()
        check_login_lock(
            email
        )  # 429 while the account is locked (brute force protection)
        try:
            data = super().validate(attrs)
        except AuthenticationFailed:
            register_login_failure(email)
            raise
        reset_login_failures(email)
        if settings.REQUIRE_EMAIL_VERIFICATION and not self.user.is_email_verified:
            raise PermissionDenied(
                detail="Email is not verified.", code="email_not_verified"
            )
        return data


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()

    def save(self, **kwargs):
        try:
            RefreshToken(self.validated_data["refresh"]).blacklist()
        except TokenError:
            raise serializers.ValidationError(
                {"refresh": "Token is invalid or expired."}
            )


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def validate_email(self, value):
        return value.strip().lower()


class UidTokenSerializer(serializers.Serializer):
    """Base for serializers that receive the uid + token from an emailed link."""

    uid = serializers.CharField()
    token = serializers.CharField()
    token_generator = None

    def validate(self, attrs):
        user = get_user_from_uid(attrs["uid"])
        if user is None or not self.token_generator.check_token(user, attrs["token"]):
            raise serializers.ValidationError({"detail": INVALID_LINK_MESSAGE})
        attrs["user"] = user
        return attrs


class VerifyEmailSerializer(UidTokenSerializer):
    token_generator = email_verification_token_generator

    def save(self, **kwargs):
        user = self.validated_data["user"]
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified"])
        return user


class PasswordResetConfirmSerializer(UidTokenSerializer):
    token_generator = password_reset_token_generator

    new_password = serializers.CharField(
        write_only=True, style={"input_type": "password"}
    )
    new_password_confirm = serializers.CharField(
        write_only=True, style={"input_type": "password"}
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs["new_password"] != attrs["new_password_confirm"]:
            raise serializers.ValidationError(
                {"new_password_confirm": "Passwords do not match."}
            )
        validate_password(attrs["new_password"], user=attrs["user"])
        return attrs

    def save(self, **kwargs):
        user = self.validated_data["user"]
        user.set_password(self.validated_data["new_password"])
        user.save(update_fields=["password"])
        return user
