"""The one-click demo: a synthetic record anyone may look at and nobody may change.

A visitor gets a throwaway account of their own, a viewer grant that ends with
the visit, and a session the server holds to reading. These pin each half:
what a visitor can see, everything they cannot do, that two visitors never
share an account, and that expired visits are cleared away.
"""

from datetime import timedelta

import pytest
from beanie import PydanticObjectId

from app.models.audit import AuditEntry
from app.models.patient import Access, Patient
from app.models.user import User, utcnow
from app.routers.auth import REFRESH_COOKIE
from app.worker import purge_demo_visitors
from tests.conftest import signup

pytestmark = pytest.mark.asyncio


async def demo_record(client) -> str:
    owner = await signup(client, "demo-owner@example.com")
    pid = (await client.post("/api/patients", headers=owner,
                             json={"display_name": "Sample Patient"})).json()["id"]
    patient = await Patient.get(PydanticObjectId(pid))
    patient.demo = True
    await patient.save()
    client.cookies.clear()
    return pid


async def visit(client) -> dict:
    client.cookies.clear()
    r = await client.post("/api/auth/demo")
    assert r.status_code == 201, r.text
    assert r.cookies.get(REFRESH_COOKIE)
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_no_demo_record_no_demo(client):
    assert (await client.post("/api/auth/demo")).status_code == 404


async def test_a_visitor_sees_the_demo_record_and_only_it(client):
    pid = await demo_record(client)
    other = await signup(client, "someone@example.com")
    private = (await client.post("/api/patients", headers=other,
                                 json={"display_name": "Private"})).json()["id"]
    h = await visit(client)

    me = (await client.get("/api/auth/me", headers=h)).json()
    assert me["demo"] is True and me["mfa_recommended"] is False
    listed = (await client.get("/api/patients", headers=h)).json()
    assert [(p["id"], p["role"]) for p in listed] == [(pid, "viewer")]
    assert (await client.get(f"/api/observations/{pid}/panels", headers=h)).status_code == 200
    assert (await client.get(f"/api/patients/{private}", headers=h)).status_code == 404


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/patients"),
    ("PATCH", "/api/auth/me"),
    ("POST", "/api/auth/mfa/setup"),
    ("POST", "/api/auth/password"),
    ("DELETE", "/api/auth/me"),
    ("POST", "/api/documents/{pid}"),
])
async def test_a_visitor_can_change_nothing(client, method, path):
    pid = await demo_record(client)
    h = await visit(client)
    r = await client.request(method, path.format(pid=pid), headers=h, json={})
    assert r.status_code == 403
    assert "read-only demo" in r.json()["detail"]
    # Refused, not signed out: the screen they are reading stays.
    assert r.headers.get("x-credential-valid") == "1"


async def test_every_visitor_is_a_different_account(client):
    """One shared account would show each visitor the others' devices and
    addresses on its Security screen."""
    await demo_record(client)
    first, second = await visit(client), await visit(client)
    ids = {(await client.get("/api/auth/me", headers=h)).json()["id"] for h in (first, second)}
    assert len(ids) == 2
    assert len((await client.get("/api/auth/sessions", headers=first)).json()) == 1


async def test_a_visit_ends_and_is_cleared_away(client):
    pid = await demo_record(client)
    h = await visit(client)
    await client.get(f"/api/patients/{pid}", headers=h)
    visitor = await User.find_one({"demo_until": {"$ne": None}})
    visitor.demo_until = utcnow() - timedelta(minutes=1)
    await visitor.save()

    assert (await client.get(f"/api/patients/{pid}", headers=h)).status_code == 401
    assert await purge_demo_visitors({}) == "1 visitors removed"
    assert await User.get(visitor.id) is None
    assert await Access.find_one(Access.user_id == visitor.id) is None
    # The trail outlives the account, as it does for any account.
    assert await AuditEntry.find_one(AuditEntry.actor_id == visitor.id) is not None
