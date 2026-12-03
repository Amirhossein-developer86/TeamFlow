from django.contrib.auth import get_user_model
from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.accounts.tasks import send_password_reset_email, send_verification_email
from apps.accounts.utils import blacklist_user_tokens

from .serializers import (
    EmailSerializer,
    LoginSerializer,
    LogoutSerializer,
    PasswordResetConfirmSerializer,
    RegisterSerializer,
    UserSerializer,
    VerifyEmailSerializer,
)

User = get_user_model()

# Anonymous endpoints are limited per IP address twice: by the general `anon` rate
# and by the stricter rate of their own `throttle_scope` (see DEFAULT_THROTTLE_RATES).
AUTH_THROTTLES = [AnonRateThrottle, ScopedRateThrottle]


class RegisterView(generics.CreateAPIView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "register"
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]

    def perform_create(self, serializer):
        user = serializer.save()
        send_verification_email.delay(user.pk)


class LoginView(TokenObtainPairView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "login"
    serializer_class = LoginSerializer


class RefreshView(TokenRefreshView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "login"


class LogoutView(generics.GenericAPIView):
    """Blacklists the refresh token. Possessing the refresh token is enough to log out."""

    serializer_class = LogoutSerializer
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response({"detail": "Logged out."}, status=status.HTTP_200_OK)


class VerifyEmailView(generics.GenericAPIView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "email_verification"
    serializer_class = VerifyEmailSerializer
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response({"detail": "Email verified."}, status=status.HTTP_200_OK)


class ResendVerificationView(generics.GenericAPIView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "email_verification"
    serializer_class = EmailSerializer
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(
            email=serializer.validated_data["email"],
            is_active=True,
            is_email_verified=False,
        ).first()
        if user:
            send_verification_email.delay(user.pk)
        # Same response whether or not the account exists (no user enumeration).
        return Response(
            {
                "detail": "If the account exists and is not verified, an email has been sent."
            },
            status=status.HTTP_200_OK,
        )


class PasswordResetRequestView(generics.GenericAPIView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "password_reset"
    serializer_class = EmailSerializer
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(
            email=serializer.validated_data["email"], is_active=True
        ).first()
        if user:
            send_password_reset_email.delay(user.pk)
        return Response(
            {"detail": "If the account exists, a password reset email has been sent."},
            status=status.HTTP_200_OK,
        )


class PasswordResetConfirmView(generics.GenericAPIView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "password_reset"
    serializer_class = PasswordResetConfirmSerializer
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        # Old sessions must not survive a password reset.
        blacklist_user_tokens(user)
        return Response(
            {"detail": "Password has been reset."}, status=status.HTTP_200_OK
        )


class MeView(generics.RetrieveUpdateAPIView):
    serializer_class = UserSerializer

    def get_object(self):
        return self.request.user
