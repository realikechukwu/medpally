"""The Account page: the light, dark or automatic switch, and its closing links."""

from __future__ import annotations

import re

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

URL = "/account/appearance/"


@pytest.fixture
def reader(client):
    user = get_user_model().objects.create_user(email="reader@example.com", password="pw12345!")
    user.profile.onboarding_completed_at = timezone.now()
    user.profile.save()
    client.force_login(user)
    return user


def _html_tag(client, url_name="accounts:account") -> str:
    return re.search(r"<html[^>]*>", client.get(reverse(url_name)).content.decode()).group()


def test_automatic_is_the_default_and_follows_the_device(client, reader):
    assert "data-appearance" not in _html_tag(client)
    body = client.get(reverse("accounts:account")).content.decode()
    assert re.search(r'value="automatic"[^>]*aria-pressed="true"', body)


def test_a_choice_is_remembered_on_every_screen(client, reader):
    resp = client.post(URL, {"appearance": "dark"})
    assert resp.status_code == 302
    assert resp.cookies["appearance"]["max-age"] == 60 * 60 * 24 * 365

    assert 'data-appearance="dark"' in _html_tag(client)
    assert 'data-appearance="dark"' in _html_tag(client, "feed:list")
    body = client.get(reverse("accounts:account")).content.decode()
    assert re.search(r'value="dark"[^>]*aria-pressed="true"', body)

    client.post(URL, {"appearance": "automatic"})
    assert "data-appearance" not in _html_tag(client)


def test_app_js_gets_the_cookie_without_a_page(client, reader):
    resp = client.post(URL, {"appearance": "light"}, headers={"X-MedPally-Navigation": "1"})
    assert resp.status_code == 204
    assert resp.cookies["appearance"].value == "light"


def test_unknown_choices_and_tampered_cookies_are_ignored(client, reader):
    assert client.post(URL, {"appearance": "sepia"}).status_code == 400
    client.cookies["appearance"] = '"><script>'
    assert "data-appearance" not in _html_tag(client)


def test_account_page_ends_with_legal_and_contact_links(client, reader):
    body = client.get(reverse("accounts:account")).content.decode()
    assert f'href="{settings.MARKETING_BASE_URL}/privacy/">Privacy</a>' in body
    assert f'href="{settings.MARKETING_BASE_URL}/terms/">Terms</a>' in body
    assert 'href="mailto:hello@marlosolutions.com">Email us</a>' in body
    assert "Emails are coming soon" not in body


def test_both_dark_palettes_are_the_same():
    """One is for a dark device, one for choosing Dark; CSS can't share them."""
    css = (settings.BASE_DIR / "static/css/app.css").read_text()

    def palette(selector: str) -> list[str]:
        block = css.split(selector + " {\n", 1)[1].split("}", 1)[0]
        return [line.strip() for line in block.splitlines() if line.strip()]

    system = palette("html.app:not([data-appearance=light])")
    assert len(system) > 30
    assert system == palette("html.app[data-appearance=dark]")
