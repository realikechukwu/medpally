"""The iPhone app's server side: devices, the switch, and the weekly send."""

from __future__ import annotations

from datetime import timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import UserJournalSubscription
from apps.catalog.models import Journal, Specialty
from apps.feed.models import FeaturedPaper
from apps.notifications.apns import Client, Result
from apps.notifications.featured import build_payload, notify_week
from apps.notifications.models import Device, FeaturedNotification
from apps.papers.models import Paper, PaperSummary
from engine.featured import week_start_for

pytestmark = pytest.mark.django_db

User = get_user_model()
TOKEN = "ab" * 32
NATIVE = {"HTTP_USER_AGENT": "Mozilla/5.0 (iPhone) MedPallyApp/1.0"}


@pytest.fixture
def week():
    return week_start_for(timezone.localdate())


@pytest.fixture
def journal():
    return Journal.objects.create(
        slug="circulation", pubmed_name="Circulation", display_name="Circulation", short_name="Circ"
    )


@pytest.fixture
def user(journal):
    user = User.objects.create_user(email="reader@example.com", password="pw12345!")
    user.profile.specialty = Specialty.objects.create(slug="cardiology", name="Cardiology")
    user.profile.onboarding_completed_at = timezone.now()
    user.profile.save()
    UserJournalSubscription.objects.create(user=user, journal=journal)
    return user


@pytest.fixture
def device(user):
    return Device.objects.create(user=user, token=TOKEN, environment="production")


def feature(user, journal, week, rank, **kwargs) -> Paper:
    day = week - timedelta(days=2)
    paper = Paper.objects.create(
        pmid=str(rank),
        title=f"Paper {rank}",
        journal=journal,
        entrez_date=day,
        feed_date=day,
        category=Paper.Category.STANDARD,
        summary_status=Paper.SummaryStatus.OK,
        **kwargs,
    )
    PaperSummary.objects.create(
        paper=paper, study_type="RCT", context="c", finding="f", so_what="s", tags=[]
    )
    FeaturedPaper.objects.create(
        paper=paper, specialty=user.profile.specialty, week_start=week, rank=rank, score=10
    )
    return paper


class FakeClient:
    def __init__(self, *results: Result) -> None:
        self.results = list(results)
        self.sent: list[tuple[str, dict]] = []

    def send(self, device, payload, *, collapse_id):
        self.sent.append((device.token, payload))
        return self.results.pop(0) if self.results else Result(ok=True)


# ---------------------------------------------------------------- devices


def test_registering_needs_a_signed_in_reader(client):
    client.post(reverse("notifications:register_device"), {"token": TOKEN})
    assert not Device.objects.exists()


def test_a_phone_belongs_to_whoever_signed_in_last(client, user, device):
    other = User.objects.create_user(email="other@example.com", password="pw12345!")
    client.force_login(other)
    response = client.post(
        reverse("notifications:register_device"), {"token": TOKEN, "environment": "production"}
    )
    assert response.status_code == 204
    assert Device.objects.get().user == other


@pytest.mark.parametrize(
    "data",
    [
        {"token": "../../x", "environment": "production"},
        {"token": TOKEN, "environment": "elsewhere"},
        {},
    ],
)
def test_malformed_registrations_are_refused(client, user, data):
    client.force_login(user)
    assert client.post(reverse("notifications:register_device"), data).status_code == 400


def test_signing_out_silences_only_this_phone(client, user):
    Device.objects.create(user=user, token="cd" * 32, environment="production")
    client.force_login(user)
    client.post(
        reverse("notifications:register_device"), {"token": TOKEN, "environment": "production"}
    )
    client.post(reverse("account_logout"))
    assert [d.token for d in Device.objects.all()] == ["cd" * 32]


# ---------------------------------------------------------------- what is sent


def test_payload_counts_only_papers_the_reader_can_open(user, journal, week):
    feature(user, journal, week, 1)
    feature(user, journal, week, 2)
    feature(user, journal, week, 3, is_visible=False)
    payload = build_payload(user, week)
    assert payload["aps"]["alert"] == {
        "title": "2 featured papers this week",
        "subtitle": "Cardiology",
        "body": "Paper 1",
    }
    assert payload["path"] == "/feed/?tab=featured"


def test_each_reader_is_notified_once_a_week(user, device, journal, week):
    feature(user, journal, week, 1)
    client = FakeClient()
    assert notify_week(client, week).notified == 1
    assert notify_week(client, week).notified == 0
    assert len(client.sent) == 1


def test_a_failed_send_is_retried_by_the_next_run(user, device, journal, week):
    feature(user, journal, week, 1)
    client = FakeClient(Result(ok=False, reason="ServiceUnavailable"))
    assert notify_week(client, week).failed == 1
    assert Device.objects.exists()
    assert notify_week(client, week).notified == 1


def test_a_dead_token_is_dropped(user, device, journal, week):
    feature(user, journal, week, 1)
    notify_week(FakeClient(Result(ok=False, reason="Unregistered")), week)
    assert not Device.objects.exists()
    assert not FeaturedNotification.objects.exists()


def test_nothing_is_sent_when_switched_off_or_empty(user, device, journal, week):
    client = FakeClient()
    assert notify_week(client, week).nothing_new == 1
    feature(user, journal, week, 1)
    user.profile.notify_featured = False
    user.profile.save()
    notify_week(client, week)
    assert client.sent == []


def test_send_command_says_when_the_key_is_missing(settings):
    settings.APNS_KEY = ""
    with pytest.raises(CommandError, match="APNS_KEY"):
        call_command("send_featured_notifications")


def test_client_signs_and_addresses_the_request(settings, device):
    key = ec.generate_private_key(ec.SECP256R1())
    settings.APNS_KEY = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    settings.APNS_KEY_ID = "KEY123"
    settings.APNS_TEAM_ID = "TEAM123"
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(410, json={"reason": "Unregistered"})

    with Client() as client:
        client._http = httpx.Client(transport=httpx.MockTransport(answer))
        result = client.send(device, {"aps": {}}, collapse_id="x")

    assert result.token_is_dead
    assert str(seen[0].url) == f"https://api.push.apple.com/3/device/{TOKEN}"
    assert seen[0].headers["apns-topic"] == settings.APNS_TOPIC
    bearer = seen[0].headers["authorization"].removeprefix("bearer ")
    assert jwt.get_unverified_header(bearer)["kid"] == "KEY123"
    assert jwt.decode(bearer, key.public_key(), algorithms=["ES256"])["iss"] == "TEAM123"


def test_if_missing_keeps_picks_readers_were_told_about(user, journal, week):
    feature(user, journal, week, 1)
    call_command("select_featured", "--if-missing")
    assert FeaturedPaper.objects.count() == 1


# ---------------------------------------------------------------- pages inside the app


def test_switch_shows_only_in_the_app_and_saves(client, user):
    client.force_login(user)
    url = reverse("accounts:account")
    assert "Weekly featured papers" not in client.get(url).content.decode()
    assert "On, every Monday" in client.get(url, **NATIVE).content.decode()
    client.post(reverse("notifications:set_featured"), {"notify_featured": "off"})
    user.profile.refresh_from_db()
    assert user.profile.notify_featured is False


def test_google_sign_in_is_left_out_of_the_app(client):
    url = reverse("account_login")
    assert "btn-google" in client.get(url).content.decode()
    assert "btn-google" not in client.get(url, **NATIVE).content.decode()


def test_a_google_only_reader_can_set_a_password_for_the_app(client, mailoutbox):
    """The sign-in page in the app tells them to, so it has to work."""
    user = User.objects.create_user(email="google@example.com")
    user.set_unusable_password()
    user.save()
    client.post(reverse("account_reset_password"), {"email": user.email})
    assert len(mailoutbox) == 1
    assert "/accounts/password/reset/key/" in mailoutbox[0].body


def test_the_app_opens_on_the_welcome_page_when_signed_out(client):
    assert client.get("/feed/", **NATIVE).url == reverse("landing")


def test_a_notification_still_leads_to_featured_after_signing_in(client):
    response = client.get("/feed/?tab=featured", **NATIVE)
    assert response.url == "/accounts/login/?next=/feed/%3Ftab%3Dfeatured"


def test_a_browser_is_still_asked_to_sign_in_for_the_feed(client):
    assert client.get("/feed/").url == "/accounts/login/?next=/feed/"
