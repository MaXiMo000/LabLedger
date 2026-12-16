import logging
import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import jwt
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from pymongo.errors import DuplicateKeyError

from app import access, blobs, mailer
from app.audit import record
from app.config import settings
from app.deps import admin_user, current_user
from app.models.alias import Alias
from app.models.document import DocumentMeta, LabDocument
from app.models.invite import Invite
from app.models.observation import Observation
from app.models.patient import RANK, Access, Patient
from app.models.session import ROTATION_GRACE, Session, device_label, idle_cutoff
from app.models.totp import UsedTotp
from app.models.user import User, utcnow
from app.ratelimit import client_ip, limiter
from app.security import (
    create_access_token,
    create_signup_token,
    decode_signup_token,
    decrypt_str,
    encrypt_field,
    hash_password,
    hash_refresh_token,
    new_recovery_codes,
    new_refresh_token,
    new_totp_secret,
    take_recovery_code,
    totp_qr_svg,
    totp_uri,
    verify_password,
    verify_totp,
)
from app.throttle import clear_code_failures, guard_code_attempts, note_code_failure

logger = logging.getLogger("labledger.auth")

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Credential endpoints are the brute-force surface, so their limits are
# deliberately tight: a human signs in a handful of times, a script does not.
# Anonymous requests are counted per client address; see app/ratelimit.py.

REFRESH_COOKIE = "ll_refresh"
# Scoped to /api/auth so the cookie is never sent to data endpoints.
COOKIE_PATH = "/api/auth"

oauth = OAuth()
if settings.google_client_id and settings.google_client_secret:
    oauth.register(
        name="google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


# ---------- schemas ----------

class RegisterIn(BaseModel):
    """Start an account: the address to confirm, and the name to give it."""

    email: EmailStr
    name: str = Field(min_length=1, max_length=100)


class RegisterOut(BaseModel):
    """The same answer for every address."""

    detail: str
    # Only where `settings.echo_links` holds: the link the email would carry.
    link: str | None = None


class CompleteIn(BaseModel):
    """The sign-up link's token, and the password its owner chooses."""

    token: str = Field(min_length=1, max_length=2000)
    # 12 chars minimum; bcrypt caps at 72 bytes and silently ignores the rest.
    password: str = Field(min_length=12, max_length=72)


class LoginIn(BaseModel):
    """Email and password credentials, plus a TOTP code once MFA is on."""

    email: EmailStr
    password: str = Field(max_length=72)
    code: str | None = Field(default=None, max_length=10)


class TokenOut(BaseModel):
    """Access token for the client to hold in memory only."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    """Public view of an account, with demographics decrypted."""

    id: str
    email: EmailStr
    name: str
    role: str
    dob: date | None = None
    sex_at_birth: str | None = None
    has_password: bool
    google_linked: bool = False
    mfa_enabled: bool = False
    # True once the account reaches a record it did not create. Now enforced
    # after `MFA_GRACE_DAYS` — see `access._require_second_factor`. Sign-in
    # itself is never blocked, so the account can always still reach the screen
    # where MFA is turned on.
    mfa_recommended: bool = False
    # When the prompt becomes a wall. None while there is no deadline.
    mfa_deadline: datetime | None = None
    recovery_codes_left: int = 0
    # A read-only demo visitor (see `demo`): the client says so on every screen.
    demo: bool = False
    # So the client can clear the screen at the same moment the server ends the
    # session, rather than leaving a ward monitor showing results until somebody
    # clicks and gets a 401.
    idle_timeout_min: int = 30


class SessionOut(BaseModel):
    """One signed-in device."""

    id: str
    device: str | None
    ip: str | None
    created_at: datetime
    last_seen: datetime
    current: bool


class MfaSetupOut(BaseModel):
    """The enrolment secret, shown once. Not active until a code is verified."""

    secret: str
    uri: str
    # Inline SVG of `uri`. Scanning beats transcribing 32 characters, but the
    # key stays available because a desktop authenticator has no camera.
    qr_svg: str


class RecoveryOut(BaseModel):
    """Recovery codes, shown once and never again."""

    codes: list[str]


class MfaCodeIn(BaseModel):
    """A six-digit TOTP code."""

    code: str = Field(max_length=10)


class ProfileIn(BaseModel):
    """Profile fields a user may change. Demographics drive reference ranges."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    dob: date | None = None
    sex_at_birth: Literal["M", "F", "X"] | None = None


async def to_user_out(user: User) -> UserOut:
    """Project a User to its public shape, decrypting demographics."""
    dob_raw = decrypt_str(user.dob_enc)
    # The same predicate the enforcement uses, so the prompt cannot stay quiet
    # while the deadline approaches.
    reaches_others = await access.reaches_others(user)
    return UserOut(
        id=str(user.id),
        email=user.email,
        name=user.name,
        role=user.role,
        dob=date.fromisoformat(dob_raw) if dob_raw else None,
        sex_at_birth=decrypt_str(user.sex_at_birth_enc),
        has_password=user.password_hash is not None,
        google_linked=user.google_sub is not None,
        mfa_enabled=user.mfa_enabled,
        mfa_recommended=reaches_others and not user.mfa_enabled and user.demo_until is None,
        mfa_deadline=(
            user.mfa_required_since + timedelta(days=settings.mfa_grace_days)
            if user.mfa_required_since and settings.mfa_grace_days and not user.mfa_enabled
            else None
        ),
        recovery_codes_left=len(user.recovery_hashes),
        demo=user.demo_until is not None,
        idle_timeout_min=settings.session_idle_timeout_min,
    )


# ---------- session helpers ----------

async def _issue_session(
    user: User, response: Response, request: Request | None = None,
    session: Session | None = None,
) -> TokenOut:
    """Open or rotate a device session, returning its access token.

    Passing `session` rotates that row's refresh hash in place — same device,
    new secret. Passing none opens a new one. The distinction is the whole
    point of the collection: rotation is a defence against a stolen cookie,
    signing in on a second device is not an attack, and the old single-hash
    design could not tell them apart.
    """
    token, token_hash = new_refresh_token()
    now = utcnow()
    ip = client_ip(request) if request else None
    ua = request.headers.get("user-agent") if request else None

    if session is None:
        session = Session(
            user_id=user.id, refresh_hash=token_hash,
            device=device_label(ua), ip=ip,
        )
        await session.insert()
        user.last_login = now
        await user.save()
    else:
        session.previous_hash = session.refresh_hash
        session.rotated_at = now
        session.refresh_hash = token_hash
        session.last_seen = now
        if ip:
            session.ip = ip
        await session.save()

    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=settings.jwt_refresh_ttl_days * 86400,
        httponly=True,
        secure=settings.is_prod,  # localhost is http in dev
        samesite="lax",  # blocks cross-site POST -> CSRF protection for /refresh
        path=COOKIE_PATH,
    )
    return TokenOut(
        access_token=create_access_token(str(user.id), user.role, str(session.id)),
        expires_in=settings.jwt_access_ttl_min * 60,
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH)


async def _detect_replay(ll_refresh: str | None) -> bool:
    """End the session if a rotated-away token is presented, and say so.

    Rotation already makes a stolen cookie useless once the real client
    refreshes — but "useless" was answered with the same 401 as an ordinary
    expiry, so a theft looked exactly like a lapsed tab and nothing acted on
    it. A token that *was* valid and has since been rotated is being presented
    by whoever lost the race to rotate it, which is one party too many.

    The safe move is to end the session rather than guess which party is the
    thief: the legitimate user signs in again, the attacker's copy dies with
    it, and the event is in the audit log for somebody to read.
    """
    if not ll_refresh:
        return False
    # Anything inside the grace window was already accepted upstream, so
    # reaching here with a previous hash means the copy is genuinely old.
    session = await Session.find_one(
        Session.previous_hash == hash_refresh_token(ll_refresh),
        Session.revoked_at == None,  # noqa: E711
    )
    if session is None:
        return False

    session.revoked_at = utcnow()
    await session.save()
    user = await User.get(session.user_id)
    logger.warning("REFRESH TOKEN REPLAY session=%s user=%s device=%s",
                   session.id, session.user_id, session.device)
    if user:
        await record("sign_out", "session", str(session.id), actor=user)
    return True


async def _session_from_cookie(ll_refresh: str | None) -> Session | None:
    """Resolve the refresh cookie to a live session.

    Also accepts the *just*-rotated token, inside `ROTATION_GRACE`. Two tabs
    both refreshing on load is ordinary, and the one that loses the race holds
    a value that went stale while its request was in flight — refusing it
    signs somebody out of their own browser for having two tabs open.
    """
    if not ll_refresh:
        return None
    presented = hash_refresh_token(ll_refresh)
    return await Session.find_one(
        {
            "revoked_at": None,
            "$or": [
                {"refresh_hash": presented},
                {"previous_hash": presented,
                 "rotated_at": {"$gt": utcnow() - ROTATION_GRACE}},
            ],
        }
    )


# ---------- email + password ----------

CHECK_INBOX = "Check your inbox: we have sent a link to finish creating your account."

# Asked of an account made before addresses were confirmed, at its next sign-in.
CONFIRM_ADDRESS = "Confirm your email address first. We have sent a link to it."


@router.post("/register", response_model=RegisterOut,
             status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("5/hour")
async def register(request: Request, body: RegisterIn):  # noqa: ARG001 - slowapi requires `request` in the signature
    """Mail a link that finishes creating an account. One answer for every address.

    The password is chosen *after* the address is proven, on the page the link
    opens. Taking it here is what made pre-hijacking work: anyone could register
    somebody else's address with a password of their own, and when the real
    owner later arrived through Google the two were merged, stranger's password
    included. Now nothing is stored until the link comes back, and the account
    is created then, verified, with a password its owner chose.

    An address that already has an account is sent a reset link instead, so its
    owner still has a way in. The response is identical either way: answering
    409 for a known address told anyone who asked who holds a record here.
    """
    user = await User.find_one(User.email == body.email)
    if user is None:
        link = f"{settings.frontend_url}/welcome/{create_signup_token(body.email, body.name)}"
        await mailer.send_signup_link(body.email, link)
    else:
        link = await _send_reset_link(user)
    return RegisterOut(detail=CHECK_INBOX, link=link if settings.echo_links else None)


@router.post("/register/complete", response_model=TokenOut,
             status_code=status.HTTP_201_CREATED)
@limiter.limit("10/hour")
async def complete_registration(request: Request, body: CompleteIn, response: Response):
    """Create the account a sign-up link describes, and open a session.

    409 for an address that has an account by now reveals nothing: only the
    holder of a link mailed to that address can ask.
    """
    try:
        claims = decode_signup_token(body.token)
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "This link is no longer valid. Start again from Create account.") from None
    taken = HTTPException(status.HTTP_409_CONFLICT,
                          "That address already has an account. Sign in, or reset your password.")
    if await User.find_one(User.email == claims["email"]):
        raise taken
    user = User(email=claims["email"], name=claims["name"],
                password_hash=hash_password(body.password), email_verified_at=utcnow())
    try:
        await user.insert()
    except DuplicateKeyError:  # the same link opened twice at once
        raise taken from None
    out = await _issue_session(user, response, request)
    await record("sign_in", "session", actor=user)
    return out


# Distinct message so the client knows to ask for a code rather than to treat
# the attempt as a bad password. It is only ever reached after the password
# has already verified, so it discloses nothing to a guesser.
MFA_REQUIRED = "Verification code required"


async def _same_device(ll_refresh: str | None, user: User) -> Session | None:
    """Return the session this browser already holds for this account, if any.

    Signing in again on a device that is already signed in is not a new device.
    Without this, every sign-in appends a row, and the device list fills with
    identical entries — which defeats its only purpose, since the question it
    answers is "is one of these not me".

    Only ever adopts a session belonging to the account that just
    authenticated, so a second account signing in on a shared browser opens its
    own session rather than taking over the first.
    """
    session = await _session_from_cookie(ll_refresh)
    return session if session and session.user_id == user.id else None


@router.post("/login", response_model=TokenOut)
@limiter.limit("10/minute")
async def login(
    request: Request, body: LoginIn, response: Response,
    ll_refresh: str | None = Cookie(default=None),
):
    """Exchange credentials for an access token and a refresh cookie."""
    user = await User.find_one(User.email == body.email)
    # Same message and roughly the same work for both failures: don't leak
    # which emails are registered.
    if user is None or user.password_hash is None:
        hash_password("dummy_password_x")  # equalize timing
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    if not verify_password(body.password, user.password_hash):
        # Failed attempts are recorded too: a run of them against one account
        # is the signal an audit trail exists to surface.
        await record("sign_in_failed", "session", actor=user)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")

    if user.email_verified_at is None:
        # An account from before addresses were confirmed: nothing shows its
        # address belongs to whoever set this password. The reset link goes to
        # the mailbox, and using it confirms the address and ends every
        # session. Not resent while one is live, so a stranger who knows the
        # password cannot use this to fill the owner's inbox.
        if not user.reset_expires_at or user.reset_expires_at < utcnow():
            await _send_reset_link(user)
        raise HTTPException(status.HTTP_403_FORBIDDEN, CONFIRM_ADDRESS)

    if user.mfa_enabled:
        # Checked only once the password has verified, so the challenge never
        # tells an attacker that an account exists or has MFA on it.
        if not body.code:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, MFA_REQUIRED)
        try:
            await _spend_second_factor(user, body.code)
        except HTTPException:
            await record("sign_in_failed", "session", actor=user)
            raise

    out = await _issue_session(user, response, request,
                               session=await _same_device(ll_refresh, user))
    await record("sign_in", "session", actor=user)
    return out


@router.post("/refresh", response_model=TokenOut)
async def refresh(
    request: Request, response: Response, ll_refresh: str | None = Cookie(default=None)
):
    """Rotate this device's refresh cookie and mint a new access token."""
    session = await _session_from_cookie(ll_refresh)
    if session is None:
        if await _detect_replay(ll_refresh):
            _clear_session_cookie(response)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session ended")
        # Either revoked, already expired, or forged. Clear it either way.
        _clear_session_cookie(response)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")

    idle = timedelta(minutes=settings.session_idle_timeout_min)
    if utcnow() - session.last_seen > idle:
        # The idle timeout is not something a refresh can walk around, or it
        # would only ever apply to clients that stopped asking.
        session.revoked_at = utcnow()
        await session.save()
        _clear_session_cookie(response)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session timed out")

    user = await User.get(session.user_id)
    if user is None:
        _clear_session_cookie(response)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    return await _issue_session(user, response, request, session=session)  # rotates


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response, ll_refresh: str | None = Cookie(default=None)):
    """End this device's session and clear the cookie."""
    session = await _session_from_cookie(ll_refresh)
    if session:
        session.revoked_at = utcnow()
        await session.save()
        user = await User.get(session.user_id)
        if user:
            await record("sign_out", "session", actor=user)
    _clear_session_cookie(response)


# ---------- devices ----------

@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(
    user: User = Depends(current_user), ll_refresh: str | None = Cookie(default=None)
):
    """Every device currently signed in to this account, newest first.

    Closes anything that has sat past the idle timeout before listing. The
    timeout is enforced when a session is *used*, so an abandoned one is never
    reaped on its own and would sit in this list indefinitely — which is how a
    single signed-in browser came to show two devices, one of them nine hours
    dead. A list nobody can trust is worse than no list, because the whole
    point of it is answering "is one of these not me".
    """
    await Session.find(
        Session.user_id == user.id,
        Session.revoked_at == None,  # noqa: E711
        {"last_seen": {"$lte": idle_cutoff()}},
    ).update({"$set": {"revoked_at": utcnow()}})

    current = await _session_from_cookie(ll_refresh)
    sessions = await Session.find(
        Session.user_id == user.id,
        Session.revoked_at == None,  # noqa: E711
    ).sort("-last_seen").to_list()
    return [
        SessionOut(
            id=str(s.id), device=s.device, ip=s.ip, created_at=s.created_at,
            last_seen=s.last_seen, current=current is not None and s.id == current.id,
        )
        for s in sessions
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(session_id: str, user: User = Depends(current_user)):
    """End one device's session.

    Takes effect on that device's next request, not at its token expiry:
    `deps.current_user` resolves this row every time.
    """
    session = await Session.get(session_id)
    # 404 rather than 403 for someone else's session, for the same reason a
    # patient they cannot reach is 404: the response must not confirm it exists.
    if session is None or session.user_id != user.id or session.revoked_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such session")
    session.revoked_at = utcnow()
    await session.save()
    await record("delete", "session", str(session.id))


@router.post("/sessions/revoke-all", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_all_sessions(user: User = Depends(current_user)):
    """Sign out of everything, this device included.

    The answer to "I think somebody has my laptop": one action that needs no
    judgement about which row in the list is the intruder.
    """
    await Session.find(
        Session.user_id == user.id,
        Session.revoked_at == None,  # noqa: E711
    ).update({"$set": {"revoked_at": utcnow()}})
    await record("delete", "session")


# ---------- password ----------

class PasswordIn(BaseModel):
    """Change, or first set, this account's password."""

    # Absent when the account has none yet — a Google sign-in adding one.
    current_password: str | None = Field(default=None, max_length=72)
    new_password: str = Field(min_length=12, max_length=72)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("10/minute")
async def change_password(
    request: Request,  # noqa: ARG001 - slowapi requires `request` in the signature
    body: PasswordIn,
    response: Response,
    user: User = Depends(current_user),
    ll_refresh: str | None = Cookie(default=None),
):
    """Set a new password, and sign every other device out.

    The current password is required even though the caller already holds a
    session, because a borrowed session is exactly the thing this defends
    against: without it, fifteen minutes of an unlocked screen is enough to
    take the account permanently.

    An account created through Google has no password to prove, so the first
    one it sets needs none. After that the rule applies as normal.

    Other sessions end here. Changing a password is what somebody does when
    they think it is known, and leaving the other copies signed in would answer
    the fear without addressing it. This device stays, so the act of securing
    the account does not also sign you out of it.
    """
    if user.password_hash is not None:
        if not body.current_password:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password required")
        if not verify_password(body.current_password, user.password_hash):
            await record("sign_in_failed", "session", actor=user)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is wrong")

    user.password_hash = hash_password(body.new_password)
    await user.save()

    keep = await _session_from_cookie(ll_refresh)
    await Session.find(
        Session.user_id == user.id,
        Session.revoked_at == None,  # noqa: E711
        {"_id": {"$ne": keep.id}} if keep else {},
    ).update({"$set": {"revoked_at": utcnow()}})

    await record("update", "account", str(user.id))
    if keep is None:
        # No cookie to keep, so nothing was spared — do not leave the browser
        # holding one that no longer resolves.
        _clear_session_cookie(response)


class ResetRequestIn(BaseModel):
    """Ask for a reset link."""

    email: EmailStr


class ResetConfirmIn(BaseModel):
    """Use one."""

    token: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=12, max_length=72)


@router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("5/hour")
async def request_password_reset(
    request: Request,  # noqa: ARG001 - slowapi requires `request` in the signature
    body: ResetRequestIn,
):
    """Send a reset link to any account with this address.

    **Always 204**, whatever is true. Answering differently for a registered
    address turns this endpoint into a way to enumerate who has an account
    here — which, on a system holding clinical records, leaks that a named
    person is a patient somewhere. The rate limit is the compensating control,
    since silence means a guesser learns nothing per attempt.

    **A Google-only account is included**, so somebody who signed up through
    Google can add a password and stop depending on it. This is a deliberate
    loosening, and it has a cost worth stating plainly: it makes control of the
    mailbox sufficient to set a password on an account that previously required
    the identity provider, whatever protections that provider had on it. What
    stands behind it afterwards is the second factor, which `confirm` leaves
    enrolled precisely so a mailbox alone is never the whole of an identity.
    Signing in with Google keeps working — a password is added, not swapped in.
    """
    user = await User.find_one(User.email == body.email.lower())
    if user is not None:
        await _send_reset_link(user)


async def _send_reset_link(user: User) -> str:
    """Store a fresh reset token, mail its link, and return the link.

    One at a time: a newer link replaces an older one, so a link forwarded or
    left in a mailbox stops working the moment another is asked for.
    """
    token, token_hash = new_refresh_token()
    user.reset_token_hash = token_hash
    user.reset_expires_at = utcnow() + timedelta(minutes=settings.password_reset_ttl_min)
    await user.save()

    link = f"{settings.frontend_url}/reset/{token}"
    await mailer.send_password_reset(user.email, link)
    await record("update", "account", str(user.id), actor=user)
    return link


@router.post("/password/reset/confirm", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("10/hour")
async def confirm_password_reset(
    request: Request,  # noqa: ARG001 - slowapi requires `request` in the signature
    body: ResetConfirmIn,
    response: Response,
):
    """Set a new password from a reset link, and end every session.

    All of them, including whoever is holding the account right now. A reset is
    what somebody does when they have lost control of an account, so leaving
    the existing sessions alive would hand the new password to a stranger and
    change nothing for the person who took it.
    """
    user = await User.find_one(
        User.reset_token_hash == hash_refresh_token(body.token)
    )
    if user is None or not user.reset_expires_at or user.reset_expires_at < utcnow():
        # Expired, spent and forged answer alike: a distinguishable "expired"
        # confirms the address had a live link, which is half an enumeration.
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "This link is no longer valid. Request another.")

    user.password_hash = hash_password(body.new_password)
    user.reset_token_hash = None
    user.reset_expires_at = None
    # Using the link proves the mailbox, and the password is now one its
    # holder chose: the two things an unconfirmed account was missing.
    user.email_verified_at = user.email_verified_at or utcnow()
    # The second factor stays on. A reset proves control of the mailbox, which
    # is exactly the thing MFA exists to not be sufficient on its own.
    await user.save()

    await Session.find(
        Session.user_id == user.id,
        Session.revoked_at == None,  # noqa: E711
    ).update({"$set": {"revoked_at": utcnow()}})

    await record("update", "account", str(user.id), actor=user)
    _clear_session_cookie(response)


# ---------- the account itself ----------

@router.get("/export")
async def export_account(user: User = Depends(current_user)):
    """Everything this account is, as JSON.

    Deliberately *not* everything it can see. A viewer on somebody else's
    record could otherwise turn one grant into a permanent private copy of
    their results, which is the opposite of what an access model is for.
    Clinical data is exported per record by its owner, from
    `GET /api/patients/{id}/export`.
    """
    sessions = await Session.find(Session.user_id == user.id).to_list()
    aliases = await Alias.find(Alias.user_id == user.id).to_list()
    grants = await Access.find(Access.user_id == user.id).to_list()
    await record("download", "account", str(user.id))
    return {
        "exported_at": utcnow(),
        "account": {
            "email": user.email, "name": user.name,
            "dob": decrypt_str(user.dob_enc),
            "sex_at_birth": decrypt_str(user.sex_at_birth_enc),
            "created_at": user.created_at, "last_login": user.last_login,
            "mfa_enabled": user.mfa_enabled,
        },
        "sessions": [
            {"device": s.device, "ip": s.ip, "created_at": s.created_at,
             "last_seen": s.last_seen, "revoked_at": s.revoked_at}
            for s in sessions
        ],
        # What this account has taught the system about how labs print names.
        "aliases": [
            {"printed_name": a.raw_name, "loinc_code": a.loinc_code,
             "created_at": a.created_at}
            for a in aliases
        ],
        "record_access": [
            {"patient_id": str(g.patient_id), "role": g.role,
             "granted_at": g.granted_at, "revoked_at": g.revoked_at}
            for g in grants
        ],
    }


class DeleteMeIn(BaseModel):
    """Proof that the person deleting the account is its owner."""

    password: str | None = Field(default=None, max_length=72)


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(body: DeleteMeIn, user: User = Depends(current_user)):
    """Delete this account, and any record only it can reach.

    Re-authenticates first. This destroys clinical data irreversibly, and a
    live session is a weaker claim than a password — an unlocked screen should
    not be enough to erase somebody's results. An account with no password of
    its own (Google-only) has nothing further to prove, and its session is the
    strongest evidence available.

    Refused while the account is the sole owner of a record somebody else can
    still reach: deleting it would take their access with it, and nobody should
    be able to destroy a colleague's data by closing their own account. Transfer
    ownership first — the error says so.

    Audit entries survive. They are append-only and carry a denormalised
    `actor_email` precisely so the trail stays readable after the actor is gone;
    a log that erases itself when somebody leaves is not a log.
    """
    if user.password_hash is not None and not verify_password(
        body.password or "", user.password_hash
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Password is wrong")

    owned = await Access.find(Access.user_id == user.id, Access.role == "owner",
                              access.live()).to_list()
    for grant in owned:
        others = await Access.find(
            Access.patient_id == grant.patient_id, access.live(),
            {"user_id": {"$ne": user.id}},
        ).count()
        if others and await access.last_owner(grant.patient_id, user.id):
            patient = await Patient.get(grant.patient_id)
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"You are the only owner of “{patient.display_name if patient else 'a record'}”, "
                "and other people can still reach it. Transfer ownership first.",
            )

    for grant in owned:
        if await access.last_owner(grant.patient_id, user.id):
            await _erase_patient(grant.patient_id)

    await Access.find(Access.user_id == user.id).delete()
    await Alias.find(Alias.user_id == user.id).delete()
    await Session.find(Session.user_id == user.id).delete()
    await UsedTotp.find(UsedTotp.user_id == user.id).delete()
    await Invite.find(Invite.email == user.email.lower()).delete()
    await record("delete", "account", str(user.id), actor=user)
    await user.delete()


async def _erase_patient(patient_id) -> None:
    """Destroy a record and everything measured from it."""
    await Observation.find(Observation.patient_id == patient_id).delete()
    docs = LabDocument.find(LabDocument.patient_id == patient_id).project(DocumentMeta)
    file_ids = [d.blob_id async for d in docs]
    await LabDocument.find(LabDocument.patient_id == patient_id).delete()
    for file_id in file_ids:
        await blobs.delete(file_id)
    await Invite.find(Invite.patient_id == patient_id).delete()
    patient = await Patient.get(patient_id)
    if patient:
        await patient.delete()


# ---------- invitations ----------

class ClaimIn(BaseModel):
    """The token from an invitation link."""

    token: str = Field(min_length=1, max_length=200)


class ClaimOut(BaseModel):
    """The record the invitation let you into."""

    patient_id: str
    display_name: str
    role: str


@router.post("/invites/claim", response_model=ClaimOut)
@limiter.limit("20/minute")
async def claim_invite(
    request: Request, body: ClaimIn, user: User = Depends(current_user),  # noqa: ARG001 - slowapi requires `request` in the signature
):
    """Accept an invitation and receive the access it offers.

    Lives on the account rather than under `/api/patients`, because the caller
    has no access to that patient yet — that is the entire point — and every
    route under the patient prefix begins by proving they do.

    Both halves are required: the link, which is unguessable, and an account
    whose confirmed address it was sent to. Expired, spent and forged all
    answer 404 alike, so a wrong token cannot be told apart from a used one.
    """
    if user.email_verified_at is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Confirm your email address first: sign in again for a link.",
                            headers={"X-Credential-Valid": "1"})
    row = await Invite.find_one(Invite.token_hash == hash_refresh_token(body.token))
    if row is None or not row.pending:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This invitation is no longer valid")
    if row.email != user.email.lower():
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"This invitation was sent to {row.email}. "
            "Sign in as that account to accept it.",
            # Signed in perfectly well, just not as the invited address. Ending
            # the session over it would be absurd — and would clear the screen
            # showing them which account to use.
            headers={"X-Credential-Valid": "1"},
        )

    patient = await Patient.get(row.patient_id)
    if patient is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This invitation is no longer valid")

    # Accepting must never cost you access you already had. An invitation
    # issued before somebody was made an owner would otherwise hand them
    # "viewer" and quietly take the record away.
    held = await access.role_for(user, patient.id)
    if held is None or RANK[row.role] > RANK[held]:
        await access.grant(user.id, patient.id, row.role, granted_by=row.invited_by,
                           expires_at=row.access_expires_at)
    # A handover completes only now that the new owner exists, so the record
    # is never ownerless; the old owner keeps clinical access.
    inviter = await User.get(row.invited_by) if row.hands_over else None
    if inviter and inviter.id != user.id and await access.role_for(inviter, patient.id) == "owner":
        await access.grant(inviter.id, patient.id, "clinician", granted_by=inviter.id)
    row.claimed_at = utcnow()
    row.claimed_by = user.id
    await row.save()
    await record("create", "account", patient.id, patient_id=patient.id)
    return ClaimOut(patient_id=str(patient.id), display_name=patient.display_name,
                    role=row.role)


# ---------- second factor ----------

@router.post("/mfa/setup", response_model=MfaSetupOut)
async def mfa_setup(user: User = Depends(current_user)):
    """Begin enrolment: mint a secret and hand back its otpauth URI.

    Stored immediately but inert — `mfa_enabled` only flips in /mfa/enable,
    once a code proves the authenticator actually holds the same secret. A
    scanned-but-unverified secret that already gated sign-in would lock the
    account out on a mistyped QR.
    """
    if user.mfa_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "MFA is already enabled")
    secret = new_totp_secret()
    user.mfa_secret_enc = encrypt_field(secret)
    await user.save()
    # Steps spent under an earlier secret say nothing about this one.
    await UsedTotp.find(UsedTotp.user_id == user.id).delete()
    uri = totp_uri(secret, user.email)
    return MfaSetupOut(secret=secret, uri=uri, qr_svg=totp_qr_svg(uri))


@router.post("/mfa/enable", response_model=RecoveryOut)
@limiter.limit("10/minute")
async def mfa_enable(
    request: Request, body: MfaCodeIn, user: User = Depends(current_user),  # noqa: ARG001 - slowapi requires `request` in the signature
):
    """Verify the first code, turn MFA on, and issue recovery codes.

    Returns the codes rather than the account, because this is the only moment
    they exist in the clear. A caller that ignores the response has locked
    themselves out of their own recovery path, so it is the whole body.
    """
    if not user.mfa_secret_enc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Start with /mfa/setup")
    # No recovery codes exist yet, so this can only be the first TOTP code.
    await _spend_second_factor(user, body.code)

    codes, hashes = new_recovery_codes()
    user.mfa_enabled = True
    user.recovery_hashes = hashes
    # The requirement is met; the clock stops and is not carried forward.
    user.mfa_required_since = None
    await user.save()
    await record("update", "account", str(user.id))
    return RecoveryOut(codes=codes)


REUSED_CODE = "That code has already been used. Wait for your app to show the next one."


async def _spend_second_factor(user: User, code: str) -> None:
    """Accept a TOTP code *or* a recovery code, each at most once, or raise 401.

    One field takes both everywhere a code is asked for: a person reaching for
    a recovery code has already lost their phone, and making them find a second
    box is a worse moment to introduce a puzzle. A TOTP code is good once: its
    time step is recorded in `UsedTotp`, whose unique index refuses a replay
    even when two requests race with the same code.

    Every route that asks for a code comes here: sign-in with a password or
    through Google, and turning MFA on, off or reissuing recovery codes. If
    only sign-in took recovery codes, somebody who had lost their
    authenticator could sign in but never turn MFA off or mint new codes, and
    would burn one per sign-in until the account was unreachable.
    """
    await guard_code_attempts(user)
    step = verify_totp(decrypt_str(user.mfa_secret_enc) or "", code)
    if step is not None:
        try:
            await UsedTotp(user_id=user.id, step=step).insert()
        except DuplicateKeyError:
            await note_code_failure(user)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, REUSED_CODE) from None
        await clear_code_failures(user)
        return

    remaining = take_recovery_code(code, user.recovery_hashes)
    if remaining is None:
        await note_code_failure(user)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid verification code")
    user.recovery_hashes = remaining
    await user.save()
    await clear_code_failures(user)


@router.post("/mfa/recovery", response_model=RecoveryOut)
@limiter.limit("10/minute")
async def mfa_new_recovery_codes(
    request: Request, body: MfaCodeIn, user: User = Depends(current_user),  # noqa: ARG001 - slowapi requires `request` in the signature
):
    """Replace the recovery codes. The old ones stop working immediately.

    Needs a current code — TOTP or one of the existing recovery codes: reissuing
    is how somebody with a borrowed session would mint themselves a permanent
    way back in.
    """
    if not user.mfa_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "MFA is not enabled")
    await _spend_second_factor(user, body.code)
    codes, user.recovery_hashes = new_recovery_codes()
    await user.save()
    await record("update", "account", str(user.id))
    return RecoveryOut(codes=codes)


@router.post("/mfa/disable", response_model=UserOut)
@limiter.limit("10/minute")
async def mfa_disable(
    request: Request, body: MfaCodeIn, user: User = Depends(current_user),  # noqa: ARG001 - slowapi requires `request` in the signature
):
    """Turn MFA off. Needs a current code — a borrowed session must not.

    A recovery code counts, which is the whole point of holding one: losing the
    authenticator is the ordinary reason to be turning this off.
    """
    if not user.mfa_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "MFA is not enabled")
    await _spend_second_factor(user, body.code)
    user.mfa_enabled = False
    user.mfa_secret_enc = None
    user.recovery_hashes = []
    await user.save()
    await record("update", "account", str(user.id))
    return await to_user_out(user)


class AdminResetIn(BaseModel):
    """The account to clear, named the way a human operator has it."""

    email: EmailStr


@router.post("/admin/mfa/reset", status_code=status.HTTP_204_NO_CONTENT)
async def admin_reset_mfa(body: AdminResetIn, admin: User = Depends(admin_user)):
    """Clear an enrolment for somebody who has lost every way back in.

    For the case where the authenticator *and* every recovery code are gone.
    The last resort, and only that. With recovery codes now accepted wherever a
    TOTP code is, a person holding one needs nobody's help; this exists for the
    case that used to require editing the database by hand.

    **Never on yourself.** An admin clearing their own enrolment here would skip
    the code that `/mfa/disable` demands, so a borrowed admin session could
    strip its own second factor — turning the one route meant to help others
    into a way to weaken the account holding the privilege.

    **Every session of theirs ends.** An enrolment is being cleared because
    control of a factor is uncertain, which is the same reason a password reset
    ends sessions. They sign back in with their password alone, which is the
    point, and re-enrol from there.

    The grace clock is deliberately *not* reset. Enrolment always works, even
    past the deadline, so nothing is blocked that they cannot themselves
    unblock — and handing out a fresh week of reaching shared records without a
    second factor is not an admin's to give.
    """
    # Identified by email, not by id: an operator has the address from whoever
    # asked, and no way to discover an object id. This is the one route where
    # naming an account confirms it exists — acceptable because the caller is
    # already an admin, for whom that is not a disclosure.
    target = await User.find_one(User.email == body.email.lower())
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such account")
    if target.id == admin.id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Use /mfa/disable for your own account — it requires a code, and this does not.",
        )
    if not target.mfa_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "MFA is not enabled on that account")

    target.mfa_enabled = False
    target.mfa_secret_enc = None
    target.recovery_hashes = []
    await target.save()
    await Session.find(
        Session.user_id == target.id,
        Session.revoked_at == None,  # noqa: E711
    ).update({"$set": {"revoked_at": utcnow()}})
    # Actor is the admin, subject is the account. Who cleared whose second
    # factor is the entire value of this record.
    await record("update", "account", str(target.id), actor=admin)


# ---------- the demo ----------

# Long enough to look around, short enough that a visitor's account is soon
# gone (`worker.purge_demo_visitors`).
DEMO_VISIT = timedelta(hours=2)


@router.post("/demo", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/hour")
async def demo(request: Request, response: Response):
    """Open the synthetic demo record, read-only, in one click.

    Each visitor gets a throwaway account of their own with a viewer grant
    that ends with the visit. One shared account would show every visitor the
    others' devices, addresses and activity on its own Security screen. A
    visitor can read the demo record and nothing else, and can change nothing
    anywhere (`deps._keep_to_reading`).
    """
    sample = await Patient.find_one(Patient.demo == True)  # noqa: E712 - a Mongo query
    if sample is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no demo record on this server.")
    until = utcnow() + DEMO_VISIT
    visitor = User(email=f"visitor-{secrets.token_hex(6)}@demo.example", name="Demo visitor",
                   email_verified_at=utcnow(), demo_until=until)
    await visitor.insert()
    await access.grant(visitor.id, sample.id, "viewer", expires_at=until)
    out = await _issue_session(visitor, response, request)
    await record("sign_in", "session", actor=visitor)
    return out


# ---------- Google OAuth ----------
#
# Google signs somebody in only as the account that Google identity is linked
# to, found by Google's subject id and never by email. An address match alone
# links nothing: that was the second half of a pre-hijack, where whoever had
# registered the address first kept their password on the merged account.
# Linking is something a signed-in user asks for, from Security, after proving
# their password. And Google is a first factor, not a second: an account with
# TOTP on is asked for its code here exactly as at the password sign-in.

# How long a half-finished Google sign-in or link may wait. Held in the signed
# session cookie, which itself expires after ten minutes.
GOOGLE_STEP_SECONDS = 300


def _fresh(request: Request, key: str) -> str | None:
    """Take a pending Google step from the session, if it is recent enough."""
    value, started = request.session.pop(key, None), request.session.pop(f"{key}_at", 0)
    return value if value and utcnow().timestamp() - started < GOOGLE_STEP_SECONDS else None


def _pending(request: Request, key: str, value: str) -> None:
    request.session[key] = value
    request.session[f"{key}_at"] = int(utcnow().timestamp())


@router.get("/google")
async def google_login(request: Request):
    """Redirect to Google's consent screen."""
    if "google" not in oauth._clients:
        raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "Google OAuth not configured")
    return await oauth.google.authorize_redirect(request, settings.google_callback_url)


class GoogleLinkIn(BaseModel):
    """Proof, before linking, that the account's owner is the one asking."""

    password: str | None = Field(default=None, max_length=72)


@router.post("/google/link", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("10/minute")
async def google_link(
    request: Request, body: GoogleLinkIn, user: User = Depends(current_user),
):
    """Mark this browser's next Google sign-in as linking to this account.

    The password is required, as it is for changing it: a linked Google account
    is a permanent way in, which a borrowed session must not be able to add.
    The browser then follows `/api/auth/google`, and the callback links.
    """
    if user.google_sub is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Google is already connected")
    if user.password_hash is not None and not verify_password(
        body.password or "", user.password_hash
    ):
        await record("sign_in_failed", "session", actor=user)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Password is wrong",
                            headers={"X-Credential-Valid": "1"})
    _pending(request, "link_uid", str(user.id))


@router.get("/google/callback")
async def google_callback(request: Request):
    """Complete the OAuth exchange: link, sign in, or ask for the second factor.

    Redirects with no token in the URL: query strings end up in server logs.
    """
    if "google" not in oauth._clients:
        raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "Google OAuth not configured")
    signin = f"{settings.frontend_url}/signin"
    try:
        token = await oauth.google.authorize_access_token(request)
    except OAuthError:
        return RedirectResponse(f"{signin}?error=oauth")

    info = token.get("userinfo") or {}
    email, sub = info.get("email"), info.get("sub")
    # An unverified address is only a claim, from whoever typed it into Google.
    if not email or not sub or info.get("email_verified") is not True:
        return RedirectResponse(f"{signin}?error=oauth")
    owner = await User.find_one(User.google_sub == sub)

    if link_uid := _fresh(request, "link_uid"):
        user = await User.get(link_uid)
        here = await _same_device(request.cookies.get(REFRESH_COOKIE), user) if user else None
        if here is None:
            return RedirectResponse(f"{signin}?error=oauth")
        security = f"{settings.frontend_url}/app/security"
        if owner is not None and owner.id != user.id:
            return RedirectResponse(f"{security}?google=taken")
        user.google_sub = sub
        await user.save()
        await record("update", "account", str(user.id), actor=user)
        return RedirectResponse(f"{security}?google=linked")

    user = owner
    if user is None:
        if await User.find_one(User.email == email):
            # An account with this address exists and is not linked to this
            # Google identity. Linking it here is the merge being prevented.
            return RedirectResponse(f"{signin}?error=google_link")
        user = User(email=email, name=info.get("name") or email.split("@")[0],
                    google_sub=sub, email_verified_at=utcnow())
        await user.insert()
    elif user.email_verified_at is None:
        user.email_verified_at = utcnow()
        await user.save()

    if user.mfa_enabled:
        _pending(request, "mfa_uid", str(user.id))
        return RedirectResponse(f"{signin}?step=code")

    # No token in the URL: set the refresh cookie and let the SPA call
    # /refresh on mount. Access tokens in query strings end up in server logs.
    response = RedirectResponse(f"{settings.frontend_url}/auth/callback")
    await _issue_session(user, response, request,
                         session=await _same_device(request.cookies.get(REFRESH_COOKIE), user))
    await record("sign_in", "session", actor=user)
    return response


@router.post("/google/code", response_model=TokenOut)
@limiter.limit("10/minute")
async def google_code(request: Request, body: MfaCodeIn, response: Response):
    """Finish a Google sign-in with the account's second factor.

    Takes a TOTP or a recovery code, through the same per-account cooldown as
    every other code check. A wrong code keeps the step open for another try.
    """
    uid = request.session.get("mfa_uid")
    started = request.session.get("mfa_uid_at", 0)
    fresh = uid and utcnow().timestamp() - started < GOOGLE_STEP_SECONDS
    user = await User.get(uid) if fresh else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "This sign-in has expired. Continue with Google again.")
    try:
        await _spend_second_factor(user, body.code)
    except HTTPException:
        await record("sign_in_failed", "session", actor=user)
        raise
    _fresh(request, "mfa_uid")  # spent: one code, one session
    out = await _issue_session(user, response, request,
                               session=await _same_device(request.cookies.get(REFRESH_COOKIE), user))
    await record("sign_in", "session", actor=user)
    return out


# ---------- profile ----------

@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)):
    """Return the signed-in account."""
    return await to_user_out(user)


@router.patch("/me", response_model=UserOut)
async def update_me(body: ProfileIn, user: User = Depends(current_user)):
    """Update profile fields, encrypting demographics at rest."""
    if body.name is not None:
        user.name = body.name
    if body.dob is not None:
        if body.dob > datetime.now(UTC).date():
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "DOB is in the future")
        user.dob_enc = encrypt_field(body.dob.isoformat())
    if body.sex_at_birth is not None:
        user.sex_at_birth_enc = encrypt_field(body.sex_at_birth)
    await user.save()
    return await to_user_out(user)
