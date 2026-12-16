"""Google sign-in: never a merge by email, never a way around the second factor.

The callback used to find an account by address and link Google to it on the
spot. Whoever had registered that address first, with a password of their own,
then shared the account with its real owner: the pre-hijack. It also took an
`email` Google had not verified, and skipped TOTP because "Google already did
the authentication" — so a stolen Google session was a whole LabLedger one.

Google is stubbed at the client: these tests drive the real callback with the
claims Google would return.
"""

import time

import pytest
from fastapi.responses import RedirectResponse

from app.models.session import Session
from app.models.user import User
from app.routers.auth import REFRESH_COOKIE, oauth
from app.security import totp_at
from tests.conftest import PASSWORD, signup

pytestmark = pytest.mark.asyncio

CALLBACK = "/api/auth/google/callback"


class FakeGoogle:
    """Answers the two calls the routes make, with fixed claims."""

    def __init__(self, claims):
        self.claims = claims

    async def authorize_access_token(self, _request):
        return {"userinfo": self.claims}

    async def authorize_redirect(self, _request, _url):
        return RedirectResponse("https://accounts.google.test/consent")


@pytest.fixture
def google(monkeypatch):
    """Set what Google will say about the person signing in."""
    def as_(email="g@example.com", sub="google-1", verified=True, name="G"):
        fake = FakeGoogle({"email": email, "sub": sub, "email_verified": verified,
                           "name": name})
        monkeypatch.setitem(oauth._clients, "google", fake)
        monkeypatch.setattr(oauth, "google", fake, raising=False)
    return as_


def landed(r) -> str:
    assert r.status_code in (302, 307), r.text
    return r.headers["location"]


async def enrol(client, h) -> str:
    secret = (await client.post("/api/auth/mfa/setup", headers=h)).json()["secret"]
    code = totp_at(secret, int(time.time()) // 30)
    assert (await client.post("/api/auth/mfa/enable", headers=h,
                              json={"code": code})).status_code == 200
    return secret


async def test_an_unverified_google_address_signs_nobody_in(client, google):
    google(verified=False)
    assert landed(await client.get(CALLBACK)).endswith("/signin?error=oauth")
    assert await User.find_one(User.email == "g@example.com") is None


async def test_a_new_google_account_is_created_confirmed(client, google):
    google()
    r = await client.get(CALLBACK)
    assert landed(r).endswith("/auth/callback")
    assert r.cookies.get(REFRESH_COOKIE)
    user = await User.find_one(User.email == "g@example.com")
    assert user.google_sub == "google-1" and user.email_verified_at is not None


async def test_google_never_links_by_address(client, google):
    """The pre-hijack. An account already holding the address stays as it is,
    and the person arriving through Google is told to sign in and link."""
    await signup(client, "a@example.com")
    client.cookies.clear()
    before = await Session.find().count()

    google(email="a@example.com", sub="google-2")
    r = await client.get(CALLBACK)
    assert landed(r).endswith("/signin?error=google_link")
    assert r.cookies.get(REFRESH_COOKIE) is None
    assert (await User.find_one(User.email == "a@example.com")).google_sub is None
    assert await Session.find().count() == before


async def test_google_does_not_skip_the_second_factor(client, google):
    h = await signup(client, "a@example.com")
    secret = await enrol(client, h)
    user = await User.find_one(User.email == "a@example.com")
    user.google_sub = "google-3"
    await user.save()
    client.cookies.clear()

    google(email="a@example.com", sub="google-3")
    r = await client.get(CALLBACK)
    assert landed(r).endswith("/signin?step=code")
    assert r.cookies.get(REFRESH_COOKIE) is None

    wrong = await client.post("/api/auth/google/code", json={"code": "000000"})
    assert wrong.status_code == 401
    # A step on from the one used to enrol: a code is good once.
    code = totp_at(secret, int(time.time()) // 30 + 1)
    ok = await client.post("/api/auth/google/code", json={"code": code})
    assert ok.status_code == 200, ok.text
    assert ok.json()["access_token"] and ok.cookies.get(REFRESH_COOKIE)

    # Spent: the same pending step cannot open a second session.
    again = await client.post("/api/auth/google/code", json={"code": code})
    assert again.status_code == 401


async def test_the_code_step_needs_a_google_sign_in_first(client):
    r = await client.post("/api/auth/google/code", json={"code": "123456"})
    assert r.status_code == 401


async def test_linking_is_asked_for_with_the_password(client, google):
    h = await signup(client, "a@example.com")
    wrong = await client.post("/api/auth/google/link", headers=h,
                              json={"password": "not-the-password"})
    assert wrong.status_code == 401
    assert wrong.headers.get("x-credential-valid") == "1"  # stays signed in

    assert (await client.post("/api/auth/google/link", headers=h,
                              json={"password": PASSWORD})).status_code == 204
    google(email="different@gmail.example", sub="google-4")
    assert landed(await client.get(CALLBACK)).endswith("/app/security?google=linked")
    assert (await User.find_one(User.email == "a@example.com")).google_sub == "google-4"


async def test_a_google_identity_links_to_one_account(client, google):
    google(email="first@example.com", sub="google-5")
    await client.get(CALLBACK)                      # creates the first account
    client.cookies.clear()

    h = await signup(client, "a@example.com")
    await client.post("/api/auth/google/link", headers=h, json={"password": PASSWORD})
    assert landed(await client.get(CALLBACK)).endswith("/app/security?google=taken")
    assert (await User.find_one(User.email == "a@example.com")).google_sub is None


async def test_without_a_request_to_link_google_does_not_link(client, google):
    """A signed-in browser arriving from Google is a sign-in, not a link."""
    await signup(client, "a@example.com")
    google(email="other@example.com", sub="google-6")
    assert landed(await client.get(CALLBACK)).endswith("/auth/callback")
    assert (await User.find_one(User.email == "a@example.com")).google_sub is None
