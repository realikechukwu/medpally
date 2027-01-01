"""Apple and Google sign-in from the iPhone app.

Tokens are really signed and really verified here; only the provider's public
key download is faked.
"""

from __future__ import annotations

import json
import re
import time

import jwt
import pytest
import responses
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

User = get_user_model()
NATIVE = {"HTTP_USER_AGENT": "Mozilla/5.0 (iPhone) MedPallyApp/1.1"}
APPLE = "com.medpally.app"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def apple_keys():
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock.get(
            "https://appleid.apple.com/auth/keys",
            json={"keys": [{**jwk, "kid": "k1", "alg": "RS256"}]},
        )
        yield mock


def _nonce(client):
    return client.post(reverse("accounts:app_sign_in_nonce")).json()["nonce"]


def _token(nonce, *, key=KEY, **claims):
    payload = {
        "iss": "https://appleid.apple.com",
        "aud": APPLE,
        "sub": "apple-1",
        "exp": int(time.time()) + 600,
        "email": "reader@example.com",
        "email_verified": True,
        "nonce": nonce,
        **claims,
    }
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": "k1"})


def _sign_in(client, token, provider="apple", **fields):
    return client.post(
        reverse("accounts:app_sign_in", args=[provider]), {"id_token": token, **fields}
    )


def _reader(email="reader@example.com", verified=True):
    user = User.objects.create_user(email=email, password="a-perfectly-fine-password-42")
    user.profile.onboarding_completed_at = timezone.now()
    user.profile.save()
    EmailAddress.objects.create(user=user, email=email, verified=verified, primary=True)
    return user


def test_a_new_reader_gets_an_account_with_their_name(client, apple_keys):
    response = _sign_in(client, _token(_nonce(client)), name="Ada Okafor")

    assert response.json() == {"redirect": "/onboarding/"}
    user = User.objects.get(email="reader@example.com")
    assert user.profile.full_name == "Ada Okafor"
    assert EmailAddress.objects.get(user=user).verified
    assert int(client.session["_auth_user_id"]) == user.pk


def test_the_same_email_opens_the_existing_account(client, apple_keys):
    user = _reader()
    response = _sign_in(client, _token(_nonce(client)))

    assert response.json() == {"redirect": "/feed/"}
    assert int(client.session["_auth_user_id"]) == user.pk
    assert SocialAccount.objects.get(provider="apple").user == user
    user.refresh_from_db()
    assert user.has_usable_password()


def test_an_unverified_email_does_not_open_someone_elses_account(client, apple_keys):
    _reader()
    _sign_in(client, _token(_nonce(client), email_verified=False))
    assert "_auth_user_id" not in client.session


@pytest.mark.parametrize(
    "bad",
    [
        {"key": OTHER_KEY},
        {"aud": "com.someone.else"},
        {"iss": "https://example.com"},
        {"exp": int(time.time()) - 600},
        {"nonce": "from-another-session"},
        {"nonce": ""},
    ],
    ids=["forged", "another app", "another issuer", "expired", "stolen", "no nonce"],
)
def test_a_token_that_is_not_ours_is_refused(client, apple_keys, bad):
    _reader()
    nonce = _nonce(client)
    response = _sign_in(client, _token(**{"nonce": nonce, **bad}))

    assert response.status_code == 400
    assert "error" in response.json()
    assert "_auth_user_id" not in client.session


def test_a_token_works_once(client, apple_keys):
    token = _token(_nonce(client))
    assert _sign_in(client, token).status_code == 200
    client.logout()
    assert _sign_in(client, token).status_code == 400


def test_a_token_is_refused_when_no_sign_in_was_started(client, apple_keys):
    assert _sign_in(client, _token("")).status_code == 400
    assert _sign_in(client, "").status_code == 400
    assert User.objects.count() == 0


def test_connecting_apple_works_with_a_hidden_email(client, apple_keys):
    user = _reader()
    client.force_login(user)
    token = _token(_nonce(client), email="x1@privaterelay.appleid.com")
    response = _sign_in(client, token, process="connect")

    assert response.json() == {"redirect": "/account/"}
    assert SocialAccount.objects.get(provider="apple").user == user
    assert User.objects.count() == 1


def test_connecting_needs_someone_signed_in(client, apple_keys):
    response = _sign_in(client, _token(_nonce(client)), process="connect")
    assert response.status_code == 400
    assert User.objects.count() == 0


def test_an_apple_id_cannot_be_moved_from_another_account(client, apple_keys):
    owner = _reader("owner@example.com")
    SocialAccount.objects.create(user=owner, provider="apple", uid="apple-1")
    client.force_login(_reader())
    _sign_in(client, _token(_nonce(client)), process="connect")
    assert SocialAccount.objects.get(provider="apple").user == owner


def test_google_checks_the_token_was_issued_to_the_app(client, settings, monkeypatch):
    settings.GOOGLE_IOS_CLIENT_ID = "ios.apps.googleusercontent.com"
    settings.SOCIALACCOUNT_PROVIDERS = {
        "google": {
            "APPS": [
                {"client_id": "web", "secret": "s", "key": ""},
                {
                    "client_id": settings.GOOGLE_IOS_CLIENT_ID,
                    "secret": "",
                    "key": "",
                    "settings": {"hidden": True},
                },
            ]
        }
    }
    monkeypatch.setattr(
        "allauth.socialaccount.internal.jwtkit.fetch_key",
        lambda *args: ("RS256", KEY.public_key()),
    )
    user = _reader()
    google = {"iss": "https://accounts.google.com", "sub": "g1", "name": "Ada"}

    web = _token(_nonce(client), aud="web", **google)
    assert _sign_in(client, web, "google").status_code == 400

    app = _token(_nonce(client), aud=settings.GOOGLE_IOS_CLIENT_ID, **google)
    assert _sign_in(client, app, "google").json() == {"redirect": "/feed/"}
    assert int(client.session["_auth_user_id"]) == user.pk


def test_an_unknown_or_unconfigured_provider_is_not_found(client, settings):
    settings.GOOGLE_IOS_CLIENT_ID = ""
    assert _sign_in(client, "x", "google").status_code == 404
    assert _sign_in(client, "x", "facebook").status_code == 404


# ------------------------------------------------------------------ the pages


@pytest.mark.parametrize("page", ["account_login", "account_signup"])
def test_the_app_offers_both_and_the_website_neither(client, settings, page):
    settings.GOOGLE_IOS_CLIENT_ID = "ios.apps.googleusercontent.com"
    body = client.get(reverse(page), **NATIVE).content.decode()
    assert 'data-native-sign-in="apple"' in body
    assert 'data-client-id="ios.apps.googleusercontent.com"' in body
    # Hidden until the page finds an app that can answer.
    assert re.search(r"data-native-sign-in-only hidden", body)

    body = client.get(reverse(page)).content.decode()
    assert "Apple" not in body
    assert body.count('class="btn-google"') == 1


def test_account_offers_apple_until_it_is_connected(client):
    user = _reader()
    client.force_login(user)
    url = reverse("accounts:account")
    assert "Connect Apple" in client.get(url, **NATIVE).content.decode()
    assert "Connect Apple" not in client.get(url).content.decode()

    SocialAccount.objects.create(user=user, provider="apple", uid="1")
    for headers in ({}, NATIVE):
        body = client.get(url, **headers).content.decode()
        assert ">Apple</div>" in body
        assert "Connect Apple" not in body
