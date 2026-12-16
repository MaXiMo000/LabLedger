"""Whose request is this: the key every rate limit counts against.

Three in-memory limiters keyed on the socket's peer address meant that behind
Render's proxy every visitor shared one bucket. One limiter now counts in
Redis, signed-in requests against their account, and anonymous ones against
the client address that trusted proxies vouch for — never an address the
client wrote into X-Forwarded-For itself.
"""

import pytest
from starlette.requests import Request

from app.config import settings
from app.main import app
from app.models.session import Session
from app.ratelimit import client_ip, limiter, rate_key
from app.security import create_access_token
from tests.conftest import signup_response


def request(peer="10.0.0.1", forwarded=None, token=None) -> Request:
    headers = []
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode()))
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return Request({"type": "http", "headers": headers, "client": (peer, 4321)})


@pytest.fixture
def hops(monkeypatch):
    return lambda n: monkeypatch.setattr(settings, "trusted_proxy_hops", n)


def test_with_no_trusted_proxy_the_peer_is_the_client(hops):
    hops(0)
    assert client_ip(request(forwarded="203.0.113.7")) == "10.0.0.1"


def test_the_address_the_proxy_appended_is_the_client(hops):
    hops(1)
    assert client_ip(request(forwarded="203.0.113.7")) == "203.0.113.7"


def test_an_address_the_client_wrote_is_ignored(hops):
    """The client sent its own header; the proxy appended the real address."""
    hops(1)
    assert client_ip(request(forwarded="6.6.6.6, 203.0.113.7")) == "203.0.113.7"
    hops(2)
    assert client_ip(request(forwarded="6.6.6.6, 203.0.113.7, 10.1.1.1")) == "203.0.113.7"


def test_no_forwarded_header_falls_back_to_the_peer(hops):
    hops(1)
    assert client_ip(request()) == "10.0.0.1"
    assert client_ip(request(forwarded=" , ")) == "10.0.0.1"


def test_fewer_entries_than_hops_uses_the_one_a_proxy_appended(hops):
    hops(2)
    assert client_ip(request(forwarded="203.0.113.7")) == "203.0.113.7"


def test_a_signed_in_request_counts_against_its_account(hops):
    hops(1)
    token = create_access_token("64b7f0c2a1b2c3d4e5f60718", "user", "sid")
    assert rate_key(request(forwarded="203.0.113.7", token=token)) == \
        "user:64b7f0c2a1b2c3d4e5f60718"


def test_a_forged_token_counts_against_the_address(hops):
    hops(1)
    assert rate_key(request(forwarded="203.0.113.7", token="forged")) == "ip:203.0.113.7"


def test_one_limiter_counted_in_redis_serves_every_limited_route():
    assert app.state.limiter is limiter
    assert limiter._storage_uri == settings.redis_url
    limited = set(limiter._route_limits)
    assert {"app.routers.auth.login", "app.routers.auth.register",
            "app.routers.documents.upload", "app.routers.documents.reprocess"} <= limited


@pytest.mark.asyncio
async def test_sessions_record_the_client_not_the_proxy(client, hops):
    hops(1)
    r = await signup_response(client, "a@example.com",
                              headers={"X-Forwarded-For": "6.6.6.6, 203.0.113.7"})
    assert r.status_code == 201
    assert (await Session.find_one()).ip == "203.0.113.7"
