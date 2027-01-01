from __future__ import annotations

from typing import Any

from django.contrib.auth.signals import user_logged_out
from django.dispatch import receiver
from django.http import HttpRequest

from .models import Device

#: Which installation this session belongs to, so signing out can silence it.
SESSION_KEY = "device_token"


@receiver(user_logged_out)
def forget_device(sender: Any, request: HttpRequest | None, user: Any, **kwargs: Any) -> None:
    """A signed-out phone stops getting the reader's notifications.

    Django sends this before it flushes the session, so the token is still here.
    """
    token = request.session.get(SESSION_KEY) if request is not None else None
    if token and user is not None:
        Device.objects.filter(token=token, user=user).delete()
