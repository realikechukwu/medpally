"""iPhones that can be notified, and what they have already been told."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class Device(models.Model):
    """One installation of the iPhone app, signed in as one reader.

    The token identifies the installation, not the person, so it is unique on
    its own: when someone else signs in on the same phone the row moves to them.
    """

    class Environment(models.TextChoices):
        # Builds run from Xcode get sandbox tokens; TestFlight and App Store
        # builds get production ones. Each only works against its own server.
        SANDBOX = "sandbox", "Sandbox (Xcode)"
        PRODUCTION = "production", "Production (TestFlight, App Store)"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="devices"
    )
    token = models.CharField(max_length=200, unique=True)
    environment = models.CharField(max_length=10, choices=Environment.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user_id}/{self.environment}/{self.token[:8]}"


class FeaturedNotification(models.Model):
    """A reader has been told about a week's featured papers.

    The unique constraint is what makes the weekly job safe to run twice.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="featured_notifications"
    )
    week_start = models.DateField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "week_start"], name="featured_notified_once")
        ]

    def __str__(self) -> str:
        return f"{self.user_id}/{self.week_start}"
