import base64
import json
import time
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from app.models import User
from tests.conftest import SEND_EMAIL, sign_up

POST = "app.services.google_auth_service.requests.post"


@pytest.fixture(autouse=True)
def google_keys(app):
    app.config.update(GOOGLE_CLIENT_ID="client-id", GOOGLE_CLIENT_SECRET="client-secret")


def _go(client, *, plan=None, state=None, **claims):
    """The whole round trip, with Google's token endpoint faked. Returns where we end up."""
    res = client.get("/api/auth/oauth/google", query_string={"plan": plan} if plan else {})
    sent = parse_qs(urlsplit(res.location).query)
    body = {
        "iss": "https://accounts.google.com",
        "aud": "client-id",
        "nonce": sent["nonce"][0],
        "exp": time.time() + 60,
        "sub": "google-1",
        "email": "owner@gmail.com",
        "email_verified": True,
        "name": "Google Owner",
        **claims,
    }
    token = "x." + base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=") + ".y"
    answer = MagicMock(json=lambda: {"id_token": token})
    with patch(POST, return_value=answer):
        res = client.get(
            "/api/auth/oauth/google/callback",
            query_string={"code": "abc", "state": state or sent["state"][0]},
        )
    return urlsplit(res.location)


def _fragment(url):
    return {key: value[0] for key, value in parse_qs(url.fragment).items()}


def _register(client, ticket, **extra):
    body = {"ticket": ticket, "agencyName": "Agencia G", "name": "Owner", "plan": "pro", **extra}
    return client.post("/api/auth/oauth/google/register", json=body)


def test_without_keys_it_says_unavailable(app, client):
    app.config["GOOGLE_CLIENT_ID"] = None
    res = client.get("/api/auth/oauth/google")
    assert res.location.endswith("/auth/callback?error=unavailable")


def test_new_person_finishes_sign_up_then_signs_in(client):
    url = _go(client, plan="pro")
    assert (url.path, url.query) == ("/register", "plan=pro")

    res = _register(client, _fragment(url)["google"])
    assert res.status_code == 201
    assert res.get_json()["user"]["email"] == "owner@gmail.com"
    assert User.query.one().google_sub == "google-1"

    url = _go(client)
    assert url.path == "/auth/callback"
    session = _fragment(url)
    assert session["accessToken"]
    assert json.loads(base64.urlsafe_b64decode(session["user"]))["agencySlug"] == "agencia-g"


def test_a_tampered_ticket_is_refused(client):
    ticket = _fragment(_go(client))["google"]
    assert _register(client, ticket + "x").status_code == 400


def test_a_ticket_cannot_create_a_second_account(client):
    ticket = _fragment(_go(client))["google"]
    assert _register(client, ticket).status_code == 201
    assert _register(client, ticket).status_code == 409


def test_existing_account_gets_linked(client):
    sign_up(client, email="owner@gmail.com")
    assert _go(client).path == "/auth/callback"
    assert User.query.one().google_sub == "google-1"


def test_email_google_does_not_host_needs_the_password(client):
    sign_up(client, email="owner@demo.com")
    url = _go(client, email="owner@demo.com")
    assert url.query == "error=use_password"
    assert User.query.one().google_sub is None


def test_unconfirmed_sign_up_loses_its_password(client):
    body = {"agencyName": "Otra", "name": "Intruso", "email": "owner@gmail.com", "password": "intruso123"}
    with patch(SEND_EMAIL):
        client.post("/api/auth/register", json=body)

    url = _go(client)
    assert url.path == "/register"
    assert _register(client, _fragment(url)["google"]).status_code == 201
    login = client.post("/api/auth/login", json={"email": "owner@gmail.com", "password": "intruso123"})
    assert login.status_code == 401


@pytest.mark.parametrize(
    "claims",
    [{"aud": "someone-else"}, {"nonce": "wrong"}, {"exp": 1}, {"iss": "https://evil.test"}],
)
def test_bad_token_claims_are_refused(client, claims):
    assert _go(client, **claims).query == "error=failed"


def test_wrong_state_is_refused(client):
    assert _go(client, state="forged").query == "error=failed"


def test_unverified_google_email_is_refused(client):
    assert _go(client, email_verified=False).query == "error=unverified"


def test_disabled_account_cannot_sign_in(app, client):
    from app.extensions import db

    sign_up(client, email="owner@gmail.com")
    User.query.one().is_active = False
    db.session.commit()
    assert _go(client).query == "error=inactive"
