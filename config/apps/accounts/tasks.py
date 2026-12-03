import logging

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail

from .utils import (
    build_token_payload,
    email_verification_token_generator,
    password_reset_token_generator,
)

logger = logging.getLogger(__name__)
User = get_user_model()


def _send(user, subject, message):
    send_mail(
        subject=subject,
        message=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
    )


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def send_verification_email(user_id):
    user = User.objects.filter(pk=user_id).first()
    if user is None or user.is_email_verified:
        return

    payload = build_token_payload(user, email_verification_token_generator)
    link = f"{settings.FRONTEND_URL}/verify-email?uid={payload['uid']}&token={payload['token']}"
    _send(
        user,
        "Verify your TeamFlow email",
        f"Hi,\n\nPlease verify your email by opening this link:\n{link}\n\n"
        "If you did not create this account, you can ignore this email.",
    )
    logger.info("Verification email sent to user %s", user.pk)


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def send_password_reset_email(user_id):
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        return

    payload = build_token_payload(user, password_reset_token_generator)
    link = f"{settings.FRONTEND_URL}/reset-password?uid={payload['uid']}&token={payload['token']}"
    _send(
        user,
        "Reset your TeamFlow password",
        f"Hi,\n\nYou can reset your password by opening this link:\n{link}\n\n"
        "If you did not request this, you can ignore this email.",
    )
    logger.info("Password reset email sent to user %s", user.pk)
