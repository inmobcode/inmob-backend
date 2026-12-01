"""Sign in with Google (OpenID Connect, authorization code flow with PKCE).

The browser goes to Google and comes back to our callback with a one-time code,
which the server trades for an ID token. Someone with an account gets a session;
someone new gets a short-lived signed ticket and finishes signing up (agency name
and plan) on /register.
"""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode

import requests
from flask import current_app, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import func

from app import i18n
from app.extensions import db
from app.models import Agency, User
from app.services import auth_service

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
# How long someone new has to fill in the rest of the sign-up form.
SIGNUP_TICKET_SECONDS = 30 * 60


class GoogleAuthError(Exception):
    """`code` is what the frontend gets in `?error=` and translates."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def enabled() -> bool:
    return bool(current_app.config["GOOGLE_CLIENT_ID"] and current_app.config["GOOGLE_CLIENT_SECRET"])


def redirect_uri() -> str:
    """Must match, character for character, one registered in Google Cloud."""
    return current_app.config["GOOGLE_REDIRECT_URI"] or url_for("auth.google_callback", _external=True)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def start() -> tuple[str, dict]:
    """The Google address to send the browser to, and what has to be remembered
    (in its signed cookie) to check the answer."""
    pending = {
        "state": secrets.token_urlsafe(24),
        "nonce": secrets.token_urlsafe(24),
        "verifier": secrets.token_urlsafe(48),
    }
    query = {
        "client_id": current_app.config["GOOGLE_CLIENT_ID"],
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": pending["state"],
        "nonce": pending["nonce"],
        "code_challenge": _b64url(hashlib.sha256(pending["verifier"].encode()).digest()),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}", pending


def fetch_identity(code: str, pending: dict) -> dict:
    """Trades the code for the ID token and returns its checked claims."""
    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": current_app.config["GOOGLE_CLIENT_ID"],
                "client_secret": current_app.config["GOOGLE_CLIENT_SECRET"],
                "redirect_uri": redirect_uri(),
                "grant_type": "authorization_code",
                "code_verifier": pending["verifier"],
            },
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()["id_token"].split(".")[1]
        # The signature isn't checked on purpose: the token comes straight from
        # Google over TLS, which OpenID Connect accepts (Core 1.0, 3.1.3.7).
        # Never use this to read a token that went through the browser.
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (requests.RequestException, KeyError, IndexError, ValueError) as err:
        current_app.logger.exception("Google token exchange failed")
        raise GoogleAuthError("failed") from err

    if (
        claims.get("iss") not in ISSUERS
        or claims.get("aud") != current_app.config["GOOGLE_CLIENT_ID"]
        or claims.get("nonce") != pending["nonce"]
        or claims.get("exp", 0) < time.time()
        or not claims.get("sub")
        or not claims.get("email")
    ):
        raise GoogleAuthError("failed")
    if claims.get("email_verified") not in (True, "true"):
        raise GoogleAuthError("unverified")
    return claims


def _google_owns_email(claims: dict) -> bool:
    """Gmail and Workspace addresses are Google's to vouch for. For any other one,
    Google only checked it once, and the mailbox may have changed hands since."""
    return claims["email"].lower().endswith("@gmail.com") or bool(claims.get("hd"))


def _user_by_email(email: str) -> User | None:
    return User.query.filter(func.lower(User.email) == email.lower()).first()


def _session_for(user: User) -> dict:
    membership = auth_service._active_membership(user)
    agency = db.session.get(Agency, membership.agency_id)
    return {"user": user, "agency": agency, **auth_service._tokens_for(user, agency)}


def sign_in(claims: dict) -> dict | None:
    """The session for this Google account, or None if they still have to sign up."""
    user = User.query.filter_by(google_sub=claims["sub"]).first()
    if user is None:
        user = _user_by_email(claims["email"])
        # No account, or one nobody ever confirmed: both go through sign-up.
        if user is None or not user.email_verified:
            return None
        if not _google_owns_email(claims):
            raise GoogleAuthError("use_password")
    if not user.is_active:
        raise GoogleAuthError("inactive")

    user.google_sub = claims["sub"]
    db.session.commit()
    return _session_for(user)


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="google-signup")


def signup_ticket(claims: dict) -> str:
    return _serializer().dumps(
        {
            "sub": claims["sub"],
            "email": claims["email"].lower(),
            "name": claims.get("name") or claims["email"].split("@")[0],
        }
    )


def register(data: dict) -> dict:
    """Finishes a sign-up started with Google. The ticket vouches for the email."""
    try:
        identity = _serializer().loads(data["ticket"], max_age=SIGNUP_TICKET_SECONDS)
    except BadSignature as err:  # includes an expired one
        raise auth_service.AuthError("Google sign-up expired", 400) from err

    user = _user_by_email(identity["email"])
    if user is not None and (user.email_verified or not user.is_active):
        raise auth_service.AuthError("Email already in use", 409)

    # They sign in with Google; "forgot password" lets them set one later. This also
    # replaces whatever password an unconfirmed sign-up with this email had chosen.
    password = secrets.token_urlsafe(32)
    if user is None:
        user, agency = auth_service.create_agency_owner(
            {**data, "email": identity["email"], "password": password}
        )
    else:
        agency = auth_service.restart_sign_up(user, {**data, "password": password})

    user.google_sub = identity["sub"]
    user.email_verified = True
    user.verify_code_hash = None
    user.verify_code_expires_at = None
    user.verify_code_attempts = 0
    user.locale = i18n.request_locale() or user.locale
    db.session.commit()
    return _session_for(user)
