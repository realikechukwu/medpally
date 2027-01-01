"""A small client for Apple's push service, using a signing key (.p8)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import httpx
import jwt
from django.conf import settings

from .models import Device

HOSTS = {
    Device.Environment.SANDBOX: "https://api.sandbox.push.apple.com",
    Device.Environment.PRODUCTION: "https://api.push.apple.com",
}

#: Apple's ways of saying a token will never work again.
DEAD_TOKEN_REASONS = {"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"}


class NotConfigured(RuntimeError):
    """The signing key is missing, so nothing can be sent."""


@dataclass(frozen=True, slots=True)
class Result:
    ok: bool
    reason: str = ""

    @property
    def token_is_dead(self) -> bool:
        return self.reason in DEAD_TOKEN_REASONS


class Client:
    """One connection for a whole run, which is how Apple asks to be used."""

    def __init__(self) -> None:
        if not (settings.APNS_KEY and settings.APNS_KEY_ID and settings.APNS_TEAM_ID):
            raise NotConfigured("Set APNS_KEY, APNS_KEY_ID and APNS_TEAM_ID to send notifications.")
        # Good for an hour, and a run takes seconds.
        self._bearer = jwt.encode(
            {"iss": settings.APNS_TEAM_ID, "iat": int(time.time())},
            settings.APNS_KEY,
            algorithm="ES256",
            headers={"kid": settings.APNS_KEY_ID},
        )
        self._http = httpx.Client(http2=True, timeout=10)

    def __enter__(self) -> Client:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._http.close()

    def send(self, device: Device, payload: dict[str, Any], *, collapse_id: str) -> Result:
        try:
            response = self._http.post(
                f"{HOSTS[Device.Environment(device.environment)]}/3/device/{device.token}",
                json=payload,
                headers={
                    "authorization": f"bearer {self._bearer}",
                    "apns-topic": settings.APNS_TOPIC,
                    "apns-push-type": "alert",
                    "apns-priority": "10",
                    # A phone that is off still hears about it within two days.
                    "apns-expiration": str(int(time.time()) + 2 * 24 * 60 * 60),
                    "apns-collapse-id": collapse_id,
                },
            )
        except httpx.HTTPError as error:
            return Result(ok=False, reason=type(error).__name__)
        if response.status_code == 200:
            return Result(ok=True)
        try:
            reason = response.json().get("reason", "")
        except ValueError:
            reason = ""
        return Result(ok=False, reason=reason or f"HTTP {response.status_code}")
