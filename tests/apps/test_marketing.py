"""The public site is isolated by hostname from the MedPally application."""

import pytest
import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings

from apps.common import find

pytestmark = pytest.mark.django_db

MARKETING_HOSTS = frozenset({"web.medpally.com", "medpally.com", "www.medpally.com"})
PUBLIC_SETTINGS = override_settings(
    ALLOWED_HOSTS=["testserver", *MARKETING_HOSTS],
    MARKETING_HOSTS=MARKETING_HOSTS,
    SITE_BASE_URL="https://app.medpally.com",
    MARKETING_BASE_URL="https://medpally.com",
)


class FakeFind:
    """Stands in for find.medpally.com so no test reaches the network."""

    def __init__(self):
        self.items = []
        self.error = None
        self.calls = 0

    def get(self, url, **kwargs):
        assert url == "https://find.medpally.com/items.json"
        assert kwargs["timeout"] == find.TIMEOUT
        self.calls += 1
        return self

    def raise_for_status(self):
        if self.error:
            raise self.error

    def json(self):
        return self.items


def item(day, **overrides):
    return {
        "id": f"item-{day}",
        "title": f"Item {day}",
        "added_at": f"2026-12-{day:02}T08:00:00Z",
    } | overrides


@pytest.fixture(autouse=True)
def fake_find(monkeypatch):
    fake = FakeFind()
    monkeypatch.setattr(find.requests, "get", fake.get)
    cache.clear()
    yield fake
    cache.clear()


@PUBLIC_SETTINGS
@pytest.mark.parametrize("host", ["web.medpally.com", "medpally.com", "www.medpally.com"])
def test_every_marketing_hostname_serves_the_public_homepage(client, host):
    response = client.get("/", HTTP_HOST=host)

    assert response.status_code == 200
    assert b"Medical papers and cardiology resources for clinicians" in response.content
    assert b'href="https://app.medpally.com/accounts/signup/"' in response.content


@PUBLIC_SETTINGS
def test_footer_has_small_plain_information_links_on_every_page(client):
    for path in ("/", "/privacy/", "/terms/", "/ai-summaries/"):
        response = client.get(path, HTTP_HOST="web.medpally.com")
        assert response.status_code == 200
        assert b'<nav class="marketing-footer-links"' in response.content
        assert b'href="/privacy/">MedPally privacy</a>' in response.content
        assert b'href="/terms/">MedPally terms</a>' in response.content
        assert b'href="https://find.medpally.com/about/">About Find</a>' in response.content
        assert b'href="https://marlosolutions.com/">Marlo Solutions Ltd</a>' in response.content


@PUBLIC_SETTINGS
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/privacy/", b"Information we collect"),
        ("/terms/", b"Not medical advice"),
        ("/ai-summaries/", b"How AI summarisation works"),
    ],
)
def test_information_pages_are_public(client, path, expected):
    response = client.get(path, HTTP_HOST="web.medpally.com")
    assert response.status_code == 200
    assert expected in response.content


@PUBLIC_SETTINGS
def test_app_routes_are_not_exposed_on_the_marketing_hostname(client):
    assert client.get("/feed/", HTTP_HOST="web.medpally.com").status_code == 404
    assert client.get("/accounts/login/", HTTP_HOST="web.medpally.com").status_code == 404
    assert client.get("/sw.js", HTTP_HOST="web.medpally.com").status_code == 404


@PUBLIC_SETTINGS
def test_app_hostname_keeps_the_existing_landing_page(client):
    response = client.get("/", HTTP_HOST="testserver")
    assert response.status_code == 200
    assert b"The week's research from the journals you actually read" in response.content


@PUBLIC_SETTINGS
def test_unfinished_signed_in_reader_can_view_the_public_site(client):
    user = get_user_model().objects.create_user(email="new@example.com", password="password")
    client.force_login(user)

    response = client.get("/privacy/", HTTP_HOST="web.medpally.com")

    assert response.status_code == 200
    assert not response.has_header("Location")


@PUBLIC_SETTINGS
@pytest.mark.parametrize("host", ["web.medpally.com", "medpally.com"])
def test_every_host_points_search_engines_at_the_main_address(client, host):
    robots = client.get("/robots.txt", HTTP_HOST=host, secure=True)
    sitemap = client.get("/sitemap.xml", HTTP_HOST=host, secure=True)
    privacy = client.get("/privacy/", HTTP_HOST=host, secure=True)

    assert b"Sitemap: https://medpally.com/sitemap.xml" in robots.content
    assert b"<loc>https://medpally.com/privacy/</loc>" in sitemap.content
    assert b'<link rel="canonical" href="https://medpally.com/privacy/">' in privacy.content


@PUBLIC_SETTINGS
def test_homepage_links_to_each_site(client):
    content = client.get("/", HTTP_HOST="web.medpally.com").content.decode()

    assert '<h2><a href="https://app.medpally.com/">MedPally</a></h2>' in content
    assert '<h2><a href="https://find.medpally.com/">MedPally Find</a></h2>' in content
    assert (
        '<h2><a href="https://aicardio.medpally.com/">AI in Cardiology Decoded</a></h2>' in content
    )
    assert 'action="https://find.medpally.com/browse/"' in content
    assert 'href="/ai-summaries/"' in content


@PUBLIC_SETTINGS
def test_homepage_lists_the_five_newest_find_listings(client, fake_find):
    fake_find.items = [item(day) for day in (3, 9, 1, 7, 5, 8)]

    content = client.get("/", HTTP_HOST="web.medpally.com").content.decode()

    positions = [content.index(f"/item/item-{day}/") for day in (9, 8, 7, 5, 3)]
    assert positions == sorted(positions)
    assert "/item/item-1/" not in content
    assert "9 December 2026" in content


@PUBLIC_SETTINGS
def test_find_listings_are_escaped_and_bad_entries_skipped(client, fake_find):
    fake_find.items = [
        item(4, title="<script>alert(1)</script>"),
        item(5, id="../../evil"),
        item(6, added_at="soon"),
        item(7, title=None),
        "not an item",
    ]

    content = client.get("/", HTTP_HOST="web.medpally.com").content.decode()

    assert "&lt;script&gt;alert(1)" in content
    assert "<script>" not in content
    assert content.count("/item/") == 1


@PUBLIC_SETTINGS
def test_homepage_works_without_find_and_does_not_keep_retrying(client, fake_find):
    fake_find.error = requests.ConnectionError("down")

    for _ in range(3):
        response = client.get("/", HTTP_HOST="web.medpally.com")
        assert response.status_code == 200
        assert b"New on Find" not in response.content
    assert fake_find.calls == 1


@PUBLIC_SETTINGS
@pytest.mark.parametrize("broken", [{"error": "moved"}, []])
def test_last_good_find_listings_survive_a_bad_refresh(client, fake_find, broken):
    fake_find.items = [item(2)]
    client.get("/", HTTP_HOST="web.medpally.com")
    fake_find.items = broken
    cache.delete(find._CHECKED_KEY)

    response = client.get("/", HTTP_HOST="web.medpally.com")

    assert fake_find.calls == 2
    assert b"Item 2" in response.content


@PUBLIC_SETTINGS
def test_account_links_name_the_product_they_belong_to(client):
    for path in ("/", "/privacy/", "/terms/", "/ai-summaries/"):
        content = client.get(path, HTTP_HOST="web.medpally.com").content.decode()
        header = content[: content.index("</header>")]
        assert 'accounts/login/">Sign in to the MedPally app</a>' in header
        assert "accounts/signup/" not in header
        # The short labels appear only in the menu, under the MedPally heading.
        menu = content[content.index("<dialog") : content.index("</dialog>")]
        medpally = menu[: menu.index("MedPally Find")]
        assert content.count(">Sign in</a>") == medpally.count(">Sign in</a>") == 1
        assert content.count(">Create a free account</a>") == 1
        assert ">Create a free account</a>" in medpally


@PUBLIC_SETTINGS
def test_privacy_notice_names_the_company_responsible(client):
    content = client.get("/privacy/", HTTP_HOST="web.medpally.com").content
    assert b"Marlo Solutions Ltd is the data controller" in content
    assert b'href="mailto:hello@marlosolutions.com"' in content
