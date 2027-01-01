"""The newest listings on MedPally Find, for the public homepage.

Find is a separate site that publishes its directory as /items.json. The
homepage is useful without it, so nothing here may slow the page down for long
or raise: if Find cannot be reached we keep showing the last list we saw, and
with no list at all the template leaves the section out.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

LATEST_COUNT = 5
REFRESH_SECONDS = 60 * 60
RETRY_SECONDS = 5 * 60
TIMEOUT = (1, 2)  # connect, read

_LATEST_KEY = "find:latest"
_CHECKED_KEY = "find:checked"
_ID = re.compile(r"[a-z0-9][a-z0-9-]*")


@dataclass(frozen=True)
class Listing:
    title: str
    url: str
    added: date


def latest_listings() -> list[Listing]:
    # add() succeeds for one caller only, so a single request refreshes the
    # list while any others carry on with the previous one.
    if cache.add(_CHECKED_KEY, True, RETRY_SECONDS):
        try:
            response = requests.get(f"{settings.FIND_BASE_URL}/items.json", timeout=TIMEOUT)
            response.raise_for_status()
            listings = _newest(response.json())
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Could not refresh the MedPally Find listings: %s", exc)
        else:
            cache.set(_LATEST_KEY, listings, None)
            cache.set(_CHECKED_KEY, True, REFRESH_SECONDS)
    latest: list[Listing] = cache.get(_LATEST_KEY, [])
    return latest


def _newest(items: Any) -> list[Listing]:
    if not isinstance(items, list):
        raise ValueError("items.json is not a list")
    dated = []
    for item in items:
        try:
            added = datetime.fromisoformat(item["added_at"])
            title, slug = item["title"].strip(), item["id"]
            if not title or not _ID.fullmatch(slug):
                continue
            listing = Listing(title, f"{settings.FIND_BASE_URL}/item/{slug}/", added.date())
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        dated.append(listing)
    if not dated:
        raise ValueError("items.json has no usable listings")
    return sorted(dated, key=lambda listing: listing.added, reverse=True)[:LATEST_COUNT]
