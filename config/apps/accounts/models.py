from django.contrib.auth.models import AbstractUser
from django.db import models

from .managers import UserManager

# Create your models here.


class User(AbstractUser):
    """Custom user: logs in with email, no username."""

    username = None
    email = models.EmailField("email address", unique=True)
    is_email_verified = models.BooleanField(default=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.email
