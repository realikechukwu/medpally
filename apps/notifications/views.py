from __future__ import annotations

import re

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from .models import Device
from .signals import SESSION_KEY

# Apple does not promise a length, only that a token is opaque bytes.
TOKEN = re.compile(r"[0-9a-f]{32,200}")


@login_required
@require_POST
def register_device(request: HttpRequest) -> HttpResponse:
    """The iPhone app reports its push token each time it opens signed in."""
    token = request.POST.get("token", "").lower()
    environment = request.POST.get("environment", "")
    if not TOKEN.fullmatch(token) or environment not in Device.Environment.values:
        return HttpResponse(status=400)
    Device.objects.update_or_create(
        token=token, defaults={"user": request.user, "environment": environment}
    )
    if request.session.get(SESSION_KEY) != token:
        request.session[SESSION_KEY] = token
    return HttpResponse(status=204)


@login_required
@require_POST
def set_featured(request: HttpRequest) -> HttpResponse:
    """The weekly featured papers switch on the Account screen."""
    choice = request.POST.get("notify_featured", "")
    if choice not in {"on", "off"}:
        return HttpResponse(status=400)
    profile = request.user.profile
    profile.notify_featured = choice == "on"
    profile.save(update_fields=["notify_featured", "updated_at"])
    return redirect("accounts:account")
