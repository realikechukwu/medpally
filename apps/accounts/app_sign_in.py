"""Google and Apple sign-in from inside the iPhone app.

Google refuses to sign anyone in inside a web view, and Apple's own sheet only
exists in native code. So the app runs the provider's sign-in, and hands the
page a signed ID token that says who the reader is. This checks that token and
then follows the same path as the website's Google button.
"""

from __future__ import annotations

import logging
import secrets

from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.helpers import complete_social_login
from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

NONCE_KEY = "app_sign_in_nonce"
FAILED = "We couldn't sign you in just now. Please try again."


def client_ids() -> dict[str, str]:
    """Who a token must have been issued to. Empty means not set up."""
    return {"apple": settings.APPLE_APP_ID, "google": settings.GOOGLE_IOS_CLIENT_ID}


@require_POST
def nonce(request: HttpRequest) -> HttpResponse:
    """A one-time value the provider signs into the token.

    It ties the token to this browser session, so one taken from elsewhere, or
    used already, is refused.
    """
    request.session[NONCE_KEY] = secrets.token_urlsafe(32)
    return JsonResponse({"nonce": request.session[NONCE_KEY]})


@require_POST
def sign_in(request: HttpRequest, provider: str) -> HttpResponse:
    client_id = client_ids().get(provider)
    if not client_id:
        raise Http404
    expected = request.session.pop(NONCE_KEY, "")
    adapter = get_adapter(request)
    try:
        login = adapter.get_provider(request, provider, client_id=client_id).verify_token(
            request, {"id_token": request.POST.get("id_token", "")}
        )
    except ValidationError:
        logger.warning("Refused a %s token from the app", provider)
        return JsonResponse({"error": FAILED}, status=400)

    claims = login.account.extra_data
    if not expected or not secrets.compare_digest(str(claims.pop("nonce", "")), expected):
        logger.warning("Refused a %s token with the wrong nonce", provider)
        return JsonResponse({"error": FAILED}, status=400)

    # Apple tells the app the reader's name once, and never puts it in the token.
    name = request.POST.get("name", "").strip()
    if provider == "apple" and name:
        claims["name"] = name[:150]

    connecting = request.POST.get("process") == "connect"
    if connecting and not request.user.is_authenticated:
        return JsonResponse({"error": FAILED}, status=400)
    login.state = {"process": "connect" if connecting else "login"}
    response = complete_social_login(request, login)
    if "Location" not in response:
        return JsonResponse({"error": FAILED}, status=400)
    return JsonResponse({"redirect": response["Location"]})
