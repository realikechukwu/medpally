from typing import Any

from django.conf import settings
from django.http import HttpRequest

APPEARANCE_COOKIE = "appearance"
# "automatic" follows the device, and is what having no cookie means.
APPEARANCE_CHOICES = [("automatic", "Automatic"), ("light", "Light"), ("dark", "Dark")]


def appearance(request: HttpRequest) -> str:
    value = request.COOKIES.get(APPEARANCE_COOKIE, "")
    return value if value in {"light", "dark"} else "automatic"


# The iPhone app adds this to its user agent. It has its own tab bar, and
# Google refuses to sign anyone in from inside an app's web view.
NATIVE_APP_MARKER = "MedPallyApp/"


def is_native_app(request: HttpRequest) -> bool:
    return NATIVE_APP_MARKER in request.headers.get("User-Agent", "")


def initials(full_name: str, email: str) -> str:
    basis = full_name.strip() or email
    words = [w for w in basis.split() if w]
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    return basis[:2].upper()


def site(request: HttpRequest) -> dict[str, Any]:
    context: dict[str, Any] = {
        "SITE_NAME": settings.SITE_NAME,
        "APPEARANCE": appearance(request),
        "SITE_BASE_URL": settings.SITE_BASE_URL,
        "MARKETING_BASE_URL": settings.MARKETING_BASE_URL,
        "FIND_BASE_URL": settings.FIND_BASE_URL,
        "AI_CARDIO_BASE_URL": settings.AI_CARDIO_BASE_URL,
        "GOOGLE_OAUTH_ENABLED": settings.GOOGLE_OAUTH_ENABLED,
        "GOOGLE_IOS_CLIENT_ID": settings.GOOGLE_IOS_CLIENT_ID,
        "NATIVE_APP": is_native_app(request),
    }
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        profile = getattr(user, "profile", None)
        full_name = profile.full_name if profile is not None else ""
        context["user_initials"] = initials(full_name, user.email)
    return context
