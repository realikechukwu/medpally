"""Tell readers that the week's featured papers are in."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from django.urls import reverse

from apps.accounts.models import User
from apps.feed.models import FeaturedPaper
from apps.feed.services import feed_queryset

from .apns import Client
from .models import Device, FeaturedNotification


@dataclass(slots=True)
class Tally:
    notified: int = 0
    nothing_new: int = 0
    failed: int = 0


def build_payload(user: User, week_start: date) -> dict[str, Any] | None:
    """The notification for one reader, or None when there is nothing to say.

    Counted through feed_queryset, so it only ever mentions papers the reader
    will find when they tap it.
    """
    specialty = user.profile.specialty
    if specialty is None:
        return None
    titles = list(
        FeaturedPaper.objects.filter(
            specialty=specialty,
            week_start=week_start,
            paper__in=feed_queryset(user).values("pk"),
        )
        .order_by("rank")
        .values_list("paper__title", flat=True)
    )
    if not titles:
        return None
    noun = "paper" if len(titles) == 1 else "papers"
    return {
        "aps": {
            "alert": {
                "title": f"{len(titles)} featured {noun} this week",
                "subtitle": specialty.name,
                # Apple rejects a payload over 4 KB, and the phone shows far less.
                "body": titles[0][:300],
            },
            "sound": "default",
            "thread-id": "featured",
        },
        "path": f"{reverse('feed:list')}?tab=featured",
    }


def readers_to_notify(week_start: date):
    return (
        User.objects.filter(is_active=True, devices__isnull=False, profile__notify_featured=True)
        .exclude(featured_notifications__week_start=week_start)
        .select_related("profile__specialty")
        .prefetch_related("devices")
        .distinct()
        .order_by("pk")
    )


def notify_week(client: Client, week_start: date) -> Tally:
    tally = Tally()
    for user in readers_to_notify(week_start):
        payload = build_payload(user, week_start)
        if payload is None:
            tally.nothing_new += 1
            continue
        # Claimed before sending, so an overlapping run cannot send it twice.
        claim, claimed = FeaturedNotification.objects.get_or_create(
            user=user, week_start=week_start
        )
        if not claimed:
            continue
        if _send_to_devices(client, user, payload, collapse_id=f"featured-{week_start}"):
            tally.notified += 1
        else:
            # Nothing arrived, so leave it for the next run to try again.
            claim.delete()
            tally.failed += 1
    return tally


def _send_to_devices(
    client: Client, user: User, payload: dict[str, Any], *, collapse_id: str
) -> bool:
    delivered = False
    for device in user.devices.all():
        result = client.send(device, payload, collapse_id=collapse_id)
        delivered = delivered or result.ok
        if result.token_is_dead:
            Device.objects.filter(pk=device.pk).delete()
    return delivered
