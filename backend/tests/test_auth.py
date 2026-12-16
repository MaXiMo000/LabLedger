from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.config import settings
from app.models.session import ROTATION_GRACE, Session
from app.models.user import User
from app.routers.auth import CHECK_INBOX, CONFIRM_ADDRESS, REFRESH_COOKIE
from app.security import (
    ALGORITHM,
    AUDIENCE,
    create_signup_token,
    decrypt_str,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)
from tests.conftest import signup_response

pytestmark = pytest.mark.asyncio


async def register(client, creds):
    return await signup_response(client, creds["email"], creds["name"], creds["password"])


async def token_for(client, creds):
    return (await register(client, creds)).json()["access_token"]


# --- creating an account ---------------------------------------------------------

async def test_registering_mails_a_link_and_stores_nothing(client, creds):
    """No account, no session, no password until the address is proven: a
    registration with somebody else's address leaves nothing behind."""
    r = await client.post("/api/auth/register",
                          json={"email": creds["email"], "name": creds["name"]})
    assert r.status_code == 202
    assert r.json()["detail"] == CHECK_INBOX
    assert "access_token" not in r.json()
    assert r.cookies.get(REFRESH_COOKIE) is None
    assert await User.find_one(User.email == creds["email"]) is None


async def test_the_link_creates_a_confirmed_account_and_a_session(client, creds):
    r = await register(client, creds)
    assert r.json()["access_token"]
    cookie = r.cookies.get(REFRESH_COOKIE)
    assert cookie, "refresh cookie must be set"
    # The refresh token is stored hashed on the device's session, never in
    # plaintext. Asserted as an equality against the expected hash rather than
    # `!= cookie`, which would also pass if the field held something unrelated.
    user = await User.find_one(User.email == creds["email"])
    session = await Session.find_one(Session.user_id == user.id)
    assert session.refresh_hash == hash_refresh_token(cookie)
    assert user.email_verified_at is not None
    assert user.name == creds["name"]


async def test_a_known_address_gets_the_same_answer(client, creds):
    """409 for a registered address told anyone who asked who holds a record
    here. Its owner is sent a reset link instead, and the account is untouched."""
    await register(client, creds)
    before = await User.find_one(User.email == creds["email"])
    client.cookies.clear()

    r = await client.post("/api/auth/register",
                          json={"email": creds["email"], "name": "Someone Else"})
    assert r.status_code == 202
    assert r.json()["detail"] == CHECK_INBOX
    assert "/reset/" in r.json()["link"]  # echoed only because no mail is configured
    after = await User.find_one(User.email == creds["email"])
    assert after.password_hash == before.password_hash and after.name == before.name
    assert await User.find(User.email == creds["email"]).count() == 1


async def test_a_link_creates_one_account_only(client, creds):
    r = await client.post("/api/auth/register",
                          json={"email": creds["email"], "name": creds["name"]})
    token = r.json()["link"].rsplit("/", 1)[1]
    body = {"token": token, "password": creds["password"]}
    assert (await client.post("/api/auth/register/complete", json=body)).status_code == 201
    again = await client.post("/api/auth/register/complete",
                              json={**body, "password": "a-different-password"})
    assert again.status_code == 409
    user = await User.find_one(User.email == creds["email"])
    assert verify_password(creds["password"], user.password_hash)  # the first one stands


async def test_short_password_rejected(client, creds):
    token = create_signup_token(creds["email"], creds["name"])
    r = await client.post("/api/auth/register/complete",
                          json={"token": token, "password": "short"})
    assert r.status_code == 422


async def test_a_foreign_or_expired_link_is_refused(client, creds):
    past = datetime.now(UTC) - timedelta(hours=1)
    forged = [
        # signed elsewhere
        jwt.encode({"email": creds["email"], "name": "x", "aud": "labledger:signup",
                    "exp": datetime.now(UTC) + timedelta(hours=1)},
                   "another-secret", algorithm=ALGORITHM),
        # expired
        jwt.encode({"email": creds["email"], "name": "x", "aud": "labledger:signup",
                    "exp": past}, settings.jwt_secret, algorithm=ALGORITHM),
        # an access token's audience
        jwt.encode({"email": creds["email"], "name": "x", "aud": AUDIENCE,
                    "exp": datetime.now(UTC) + timedelta(hours=1)},
                   settings.jwt_secret, algorithm=ALGORITHM),
    ]
    for token in forged:
        r = await client.post("/api/auth/register/complete",
                              json={"token": token, "password": creds["password"]})
        assert r.status_code == 400
    assert await User.find_one(User.email == creds["email"]) is None


async def test_a_signup_link_is_not_an_access_token(client, creds):
    await register(client, creds)
    token = create_signup_token(creds["email"], creds["name"])
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403


async def test_an_unconfirmed_account_confirms_through_its_mailbox(client, creds):
    """Accounts made before addresses were confirmed. The password alone opens
    nothing; the link goes to the mailbox, and using it confirms the address."""
    await User(email=creds["email"], name="Legacy",
               password_hash=hash_password(creds["password"])).insert()
    login = {"email": creds["email"], "password": creds["password"]}

    r = await client.post("/api/auth/login", json=login)
    assert r.status_code == 403
    assert r.json()["detail"] == CONFIRM_ADDRESS
    assert r.cookies.get(REFRESH_COOKIE) is None
    user = await User.find_one(User.email == creds["email"])
    sent = user.reset_token_hash
    assert sent

    # Not resent while that link is live: knowing the password must not be a
    # way to fill the owner's inbox.
    await client.post("/api/auth/login", json=login)
    assert (await User.find_one(User.email == creds["email"])).reset_token_hash == sent

    # The link's holder chooses a password, which confirms the address.
    token, user.reset_token_hash = new_refresh_token()
    await user.save()
    r = await client.post("/api/auth/password/reset/confirm",
                          json={"token": token, "new_password": "a-fresh-password-1"})
    assert r.status_code == 204
    assert (await User.find_one(User.email == creds["email"])).email_verified_at is not None
    r = await client.post("/api/auth/login",
                          json={"email": creds["email"], "password": "a-fresh-password-1"})
    assert r.status_code == 200


async def test_a_wrong_password_sends_no_link(client, creds):
    await User(email=creds["email"], name="Legacy",
               password_hash=hash_password(creds["password"])).insert()
    r = await client.post("/api/auth/login",
                          json={"email": creds["email"], "password": "wrong-password-x"})
    assert r.status_code == 401
    assert (await User.find_one(User.email == creds["email"])).reset_token_hash is None


# --- signing in ----------------------------------------------------------------

async def test_login_wrong_password_is_401(client, creds):
    await register(client, creds)
    r = await client.post(
        "/api/auth/login", json={"email": creds["email"], "password": "wrong-password-x"}
    )
    assert r.status_code == 401


async def test_login_unknown_email_gives_same_error_as_wrong_password(client, creds):
    r = await client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "whatever-1234"}
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid email or password"  # no user enumeration


async def test_me_requires_token(client):
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_me_with_token(client, creds):
    token = await token_for(client, creds)
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["email"] == creds["email"]
    assert r.json()["has_password"] is True


async def test_expired_token_is_401_not_403(client, creds):
    """The whole point of short access tokens: expiry must tell the client to
    refresh (401), not to log out (403). Quiz-App conflates these."""
    reg = await register(client, creds)
    user = await User.find_one(User.email == creds["email"])
    past = datetime.now(UTC) - timedelta(hours=1)
    expired = jwt.encode(
        {"sub": str(user.id), "role": "user", "aud": AUDIENCE, "iat": past, "exp": past},
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401
    assert reg.status_code == 201


async def test_token_signed_with_another_secret_is_403(client, creds):
    await register(client, creds)
    forged = jwt.encode(
        {"sub": "0" * 24, "role": "admin", "aud": AUDIENCE,
         "exp": datetime.now(UTC) + timedelta(hours=1)},
        "some-other-apps-secret",
        algorithm=ALGORITHM,
    )
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 403


async def test_token_without_labledger_audience_is_rejected(client, creds):
    """A token minted by another app on the same secret must not work here."""
    await register(client, creds)
    user = await User.find_one(User.email == creds["email"])
    cross_app = jwt.encode(
        {"sub": str(user.id), "role": "user", "aud": "quiz-app",
         "exp": datetime.now(UTC) + timedelta(hours=1)},
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {cross_app}"})
    assert r.status_code == 403


async def test_refresh_rotates_and_old_token_stops_working(client, creds):
    await register(client, creds)
    first = client.cookies.get(REFRESH_COOKIE)

    r = await client.post("/api/auth/refresh")
    assert r.status_code == 200
    second = r.cookies.get(REFRESH_COOKIE)
    assert second and second != first, "refresh token must rotate"

    # Replaying the old cookie must fail — this is how stolen-token reuse
    # surfaces. Aged past ROTATION_GRACE first: inside that window a stale
    # token is two tabs racing on load rather than a theft, and refusing it
    # signed people out of their own browser for having two tabs open.
    user = await User.find_one(User.email == creds["email"])
    session = await Session.find_one(Session.user_id == user.id)
    session.rotated_at = session.rotated_at - ROTATION_GRACE - timedelta(seconds=1)
    await session.save()

    client.cookies.clear()
    assert (await client.post("/api/auth/refresh",
                              headers={"Cookie": f"{REFRESH_COOKIE}={first}"})
            ).status_code == 401


async def test_logout_invalidates_refresh(client, creds):
    await register(client, creds)
    assert (await client.post("/api/auth/logout")).status_code == 204
    assert (await client.post("/api/auth/refresh")).status_code == 401


async def test_dob_is_encrypted_at_rest(client, creds):
    token = await token_for(client, creds)
    auth = {"Authorization": f"Bearer {token}"}
    r = await client.patch(
        "/api/auth/me", json={"dob": "1996-04-12", "sex_at_birth": "M"}, headers=auth
    )
    assert r.status_code == 200
    assert r.json()["dob"] == "1996-04-12"  # decrypts correctly on read

    user = await User.find_one(User.email == creds["email"])
    assert isinstance(user.dob_enc, bytes)
    assert b"1996" not in user.dob_enc  # ciphertext, not plaintext
    assert decrypt_str(user.dob_enc) == "1996-04-12"


async def test_future_dob_rejected(client, creds):
    token = await token_for(client, creds)
    r = await client.patch(
        "/api/auth/me", json={"dob": "2099-01-01"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 422


async def test_health(client):
    assert (await client.get("/api/health")).json()["status"] == "ok"
