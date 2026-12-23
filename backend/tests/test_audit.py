"""Audit trail.

The point of these tests is coverage, not behaviour: a log with gaps is worse
than no log, because it implies a completeness it does not have. So the main
test walks the whole clinical API surface and asserts every call left a trace.
"""

import asyncio
import re
from datetime import datetime
from pathlib import Path
from typing import get_args

import pytest

from app.audit import record, verify_chain
from app.models.audit import AuditAction, AuditEntry, ResourceType
from app.worker import process_document
from tests.conftest import signup

pytestmark = pytest.mark.asyncio

PDF = (Path(__file__).parent / "fixtures" / "quest_style.pdf").read_bytes()


async def signed_in(client, email="audit@example.com"):
    """Returns (headers, patient_id)."""
    h = await signup(client, email, "Audit")
    pid = (await client.post("/api/patients", headers=h,
           json={"display_name": "Subject"})).json()["id"]
    return h, pid


async def with_document(client, h, pid):
    doc_id = (await client.post(f"/api/documents/{pid}", headers=h,
              files={"file": ("q.pdf", PDF, "application/pdf")})).json()["id"]
    await process_document({}, doc_id)
    return doc_id


# --- coverage ---------------------------------------------------------------

async def test_every_clinical_route_leaves_a_trace(client):
    """Walk the API and assert the log grew for each call.

    This is the test that fails when someone adds a route and forgets the
    audit, which is the whole reason the write lives in repo.py rather than in
    handlers.
    """
    h, pid = await signed_in(client)
    doc_id = await with_document(client, h, pid)
    obs = (await client.get(f"/api/documents/item/{doc_id}", headers=h)).json()["observations"]
    mapped = next(o for o in obs if o["loinc_code"])

    calls = [
        ("GET", f"/api/documents/{pid}"),
        ("GET", f"/api/documents/item/{doc_id}"),
        ("GET", f"/api/documents/item/{doc_id}/file"),
        ("GET", f"/api/observations/{pid}/panels"),
        ("GET", f"/api/observations/{pid}/series?loinc={mapped['loinc_code']}"),
        ("GET", f"/api/observations/item/{mapped['id']}"),
        ("GET", f"/api/review/{pid}"),
    ]

    for method, url in calls:
        before = await AuditEntry.find().count()
        r = await client.request(method, url, headers=h)
        assert r.status_code == 200, f"{method} {url} -> {r.status_code}"
        after = await AuditEntry.find().count()
        assert after > before, f"{method} {url} left no audit entry"


async def test_upload_and_delete_are_recorded(client):
    h, pid = await signed_in(client)
    doc_id = await with_document(client, h, pid)
    assert await AuditEntry.find(
        AuditEntry.action == "create", AuditEntry.resource == "document"
    ).count() == 1

    await client.delete(f"/api/documents/item/{doc_id}", headers=h)
    assert await AuditEntry.find(AuditEntry.action == "delete").count() == 1


async def test_downloading_the_pdf_is_recorded_distinctly(client):
    """Taking a copy of the source PDF is the most sensitive action in the API,
    and must be distinguishable from merely viewing the extracted rows."""
    h, pid = await signed_in(client)
    doc_id = await with_document(client, h, pid)
    await client.get(f"/api/documents/item/{doc_id}/file", headers=h)
    entry = await AuditEntry.find_one(AuditEntry.action == "download")
    assert entry and entry.resource == "document"


async def test_confirming_a_mapping_is_recorded(client):
    h, pid = await signed_in(client)
    await with_document(client, h, pid)
    item = (await client.get(f"/api/review/{pid}", headers=h)).json()[0]
    code = item["proposed_loinc"] or item["candidates"][0]["loinc_code"]
    await client.post(f"/api/review/item/{item['observation_id']}/confirm",
                      json={"loinc_code": code}, headers=h)
    assert await AuditEntry.find(AuditEntry.action == "confirm").count() == 1


# --- session events ---------------------------------------------------------

async def test_sign_in_and_failed_sign_in_are_both_recorded(client):
    """A run of failures against one account is exactly the pattern an audit
    trail exists to surface."""
    await signed_in(client, "sessions@example.com")  # creating it is the first
    assert await AuditEntry.find(AuditEntry.action == "sign_in").count() == 1

    await client.post("/api/auth/login", json={
        "email": "sessions@example.com", "password": "correct-horse-battery"})
    assert await AuditEntry.find(AuditEntry.action == "sign_in").count() == 2

    await client.post("/api/auth/login", json={
        "email": "sessions@example.com", "password": "wrong-password-here"})
    assert await AuditEntry.find(AuditEntry.action == "sign_in_failed").count() == 1


# --- what the log must never contain ----------------------------------------

# What each kind of resource id may be: an object id, a LOINC code, a panel key.
# Written out here rather than imported, so the app cannot loosen it unnoticed.
IDENTIFIER = re.compile(r"[0-9a-f]{24}|\d{1,7}-\d|[a-z][a-z_]{0,31}")


async def test_the_log_holds_no_clinical_content(client):
    """Ids and actions only. An audit trail that leaks the data it protects is
    a second copy of the problem — and a filename alone can be a diagnosis.

    Checked field by field against what each may hold. Searching the joined
    text for a value such as "18" failed whenever a random id contained those
    digits, and would fail every time on a LOINC code such as 718-7."""
    h, pid = await signed_in(client)
    doc_id = await with_document(client, h, pid)
    await client.get(f"/api/documents/item/{doc_id}", headers=h)
    await client.get(f"/api/observations/{pid}/series", headers=h, params={"loinc": "2276-4"})
    # Free text in a parameter is the caller's, and is not copied in.
    await client.get(f"/api/observations/{pid}/series", headers=h,
                     params={"loinc": "FERRITIN, SERUM 18 ng/mL"})

    entries = await AuditEntry.find().to_list()
    assert entries
    for e in entries:
        assert e.action in get_args(AuditAction)
        assert e.resource in get_args(ResourceType)
        assert e.resource_id is None or IDENTIFIER.fullmatch(e.resource_id), e.resource_id
    assert "2276-4" in {e.resource_id for e in entries}  # the code read is recorded


# --- reading the trail ------------------------------------------------------

async def test_trail_is_scoped_to_the_caller(client):
    a, pid_a = await signed_in(client, "owner@example.com")
    await with_document(client, a, pid_a)

    b, _ = await signed_in(client, "other@example.com")
    mine = (await client.get("/api/audit", headers=b)).json()
    assert all(e["actor_email"] == "other@example.com" for e in mine)


async def test_trail_requires_auth(client):
    assert (await client.get("/api/audit")).status_code == 401


async def test_trail_is_newest_first(client):
    h, pid = await signed_in(client)
    await with_document(client, h, pid)
    await client.get(f"/api/documents/{pid}", headers=h)
    rows = (await client.get("/api/audit", headers=h)).json()
    # As times, not text: a time on a whole second is sent as "...:40Z" and
    # one just after as "...:40.009000Z", and as text "Z" sorts after ".".
    times = [datetime.fromisoformat(r["at"]) for r in rows]
    assert times == sorted(times, reverse=True)


async def test_no_route_can_alter_the_log(client):
    """Append-only is enforced by there being nothing to call."""
    h, _ = await signed_in(client)
    for method in ("post", "put", "patch", "delete"):
        r = await getattr(client, method)("/api/audit", headers=h)
        assert r.status_code in (404, 405)


# --- the chain -----------------------------------------------------------------

async def test_the_trail_is_one_unbroken_chain(client):
    h, pid = await signed_in(client)
    await client.get(f"/api/patients/{pid}", headers=h)
    await client.get(f"/api/observations/{pid}/panels", headers=h)

    entries = await AuditEntry.find({"seq": {"$type": "number"}}).sort("+seq").to_list()
    assert [e.seq for e in entries] == list(range(1, len(entries) + 1))
    assert await verify_chain() is None


async def test_an_altered_entry_breaks_the_chain_where_it_was_changed(client):
    h, pid = await signed_in(client)
    for _ in range(3):
        await client.get(f"/api/patients/{pid}", headers=h)
    raw = AuditEntry.get_pymongo_collection()
    await raw.update_one({"seq": 2}, {"$set": {"action": "list"}})
    assert await verify_chain() == 2


async def test_a_removed_entry_breaks_the_chain(client):
    h, pid = await signed_in(client)
    for _ in range(3):
        await client.get(f"/api/patients/{pid}", headers=h)
    await AuditEntry.get_pymongo_collection().delete_one({"seq": 2})
    assert await verify_chain() == 3


async def test_a_rehashed_forgery_still_fails_without_the_key(client):
    """Recomputing a plain hash after editing would hide the edit; the chain is
    keyed, so write access to the database is not enough."""
    import hashlib

    h, pid = await signed_in(client)
    await client.get(f"/api/patients/{pid}", headers=h)
    raw = AuditEntry.get_pymongo_collection()
    forged = hashlib.sha256(b"edited").hexdigest()
    await raw.update_one({"seq": 1}, {"$set": {"action": "list", "hash": forged}})
    assert await verify_chain() == 1


async def test_concurrent_writers_form_one_line(client):
    from app.models.user import User

    await signed_in(client)
    actor = await User.find_one()
    await asyncio.gather(*(record("read", "patient", actor=actor) for _ in range(20)))
    seqs = sorted(e.seq for e in await AuditEntry.find({"seq": {"$type": "number"}}).to_list())
    assert seqs == list(range(1, len(seqs) + 1))
    assert await verify_chain() is None


async def test_an_access_that_cannot_be_recorded_is_refused(client, monkeypatch):
    """Fails closed: no audit entry, no data."""
    from pymongo.errors import ServerSelectionTimeoutError

    h, pid = await signed_in(client)

    async def unreachable(*_a, **_k):
        raise ServerSelectionTimeoutError("audit store down")

    monkeypatch.setattr(AuditEntry, "insert", unreachable)
    r = await client.get(f"/api/patients/{pid}", headers=h)
    assert r.status_code == 503
    assert "Subject" not in r.text
