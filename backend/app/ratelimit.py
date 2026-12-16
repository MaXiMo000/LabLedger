"""One rate limiter for the whole API, counted in Redis.

There used to be three, one per module, each counting in its own process's
memory and keyed on `request.client.host`. Behind Render's proxy that address
is the proxy's, so every visitor most likely shared one bucket: ten sign-ins a
minute for everybody at once, and a restart forgot every count. Now there is
one limiter, its counts live in the Redis the job queue already uses, and a
request is bucketed by:

* its account, when it carries a valid access token. Limits on uploads or on
  code attempts belong to whoever is signed in, on whatever network;
* otherwise its client address, as `client_ip` derives it.

If Redis is unreachable the limiter counts in process memory until it is
back, rather than failing every limited route.
"""

import jwt
from slowapi import Limiter
from starlette.requests import Request

from app.config import settings
from app.security import decode_access_token


def client_ip(request: Request) -> str:
    """Return the address that sent this request, as far as trusted proxies vouch for it.

    Each proxy appends the address it received the request from to
    X-Forwarded-For, so with `trusted_proxy_hops` proxies in front of the app
    the entry that many places from the right is the one the outermost of them
    saw. Entries further left came from the client and prove nothing, so they
    are never read. With no trusted proxies, the socket's peer is the answer.
    """
    peer = request.client.host if request.client else "unknown"
    hops = settings.trusted_proxy_hops
    if hops <= 0:
        return peer
    forwarded = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",")]
    forwarded = [h for h in forwarded if h]
    if not forwarded:
        return peer
    # Fewer entries than hops: the request came through fewer proxies than
    # configured, and the leftmost entry is still one a proxy appended.
    return forwarded[-min(hops, len(forwarded))]


def rate_key(request: Request) -> str:
    """Bucket a request by the account its token names, else by client address."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        try:
            return f"user:{decode_access_token(token)['sub']}"
        except (jwt.PyJWTError, KeyError):
            pass
    return f"ip:{client_ip(request)}"


limiter = Limiter(
    key_func=rate_key,
    storage_uri=settings.redis_url,
    key_prefix="labledger:limits",
    in_memory_fallback_enabled=True,
    # Tests share one client address; the limits themselves are slowapi's.
    enabled=not settings.is_test,
)
