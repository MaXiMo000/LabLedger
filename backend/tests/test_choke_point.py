"""The choke point, checked rather than trusted.

`access.require` is the gate in front of every patient's record. It resolves the
caller's reach at the role the action needs, enforces the second factor on a
record shared with them, and writes the audit entry, always together. Routes
that name a patient declare it as a dependency (`access.require_patient`);
routes that name a document or an observation reach it through `repo.py`.

Thirty handlers means twenty-nine correct ones and one that forgot, so the
guarantee is checked here in two halves:

* The route table, read without a database. A new route either reaches the gate
  or its author has to add it to `NO_RECORD_DATA` and say, in writing, why it
  does not. That allowlist is the mechanism.
* Every route under `/{patient_id}`, driven against a real database, and all
  three properties asserted for each one: a stranger gets 404, a co-owner whose
  second factor is overdue gets 403, and the owner's call leaves an audit entry
  on the record naming the gate's action.
"""

import inspect
from datetime import timedelta

import pytest
from beanie import PydanticObjectId
from fastapi.routing import APIRoute, iter_route_contexts

from app import access
from app.config import settings
from app.main import app
from app.models.audit import AuditEntry
from app.models.user import User, utcnow
from tests.conftest import signup

# Routes that reach no patient's clinical data, each with the reason.
#
# Adding an entry here is a decision, and it should be an uncomfortable one:
# everything below is either about the caller's own account, about reference
# data that belongs to nobody, or about the sign-in machinery itself.
NO_RECORD_DATA = {
    ("GET", "/api/health"): "liveness only, and deliberately free of detail",
    ("GET", "/api/review/loinc/search"): "the LOINC table is reference data, not anyone's",
    # The one route that creates the thing everything else scopes against.
    # There is no existing record to check reach on; it calls `access.grant` to
    # make the creator its owner, which is the first grant rather than a check
    # of one.
    ("POST", "/api/patients"): "creates the record and grants its first owner",
    # Lists every reachable record through `access.reachable_patients`, the
    # list's version of the gate: it locks records whose second factor is due
    # and records each one it names. Asserted directly below.
    ("GET", "/api/patients"): "gated per record by access.reachable_patients",
    # Aliases are per-user, not per-patient: they are how a lab prints things,
    # belonging to whoever made that judgement. The two that change results
    # pass every record they touch through `access.require` first.
    ("GET", "/api/review/aliases"): "user-scoped; counts rows on reachable records",
    ("PATCH", "/api/review/aliases/{alias_id}"): "user-scoped; gates each record it re-codes",
    ("DELETE", "/api/review/aliases/{alias_id}"): "user-scoped; gates each record it re-codes",
    # The caller's own history, scoped to their own id.
    ("GET", "/api/audit"): "the caller's own trail, filtered on actor_id",
}


def routes():
    """Every API route as (method, full path, route), included routers expanded."""
    for ctx in iter_route_contexts(app.routes):
        if isinstance(ctx.original_route, APIRoute):
            for method in sorted(ctx.methods - {"HEAD", "OPTIONS"}):
                yield method, ctx.path, ctx.original_route


def gate_of(route: APIRoute):
    """The `require_patient` gate this route declares, or None."""
    for dep in route.dependant.dependencies:
        if hasattr(dep.call, "choke_point"):
            return dep.call.choke_point
    return None


def source(endpoint) -> str:
    try:
        return inspect.getsource(endpoint)
    except (OSError, TypeError):  # pragma: no cover - C-level or generated
        return ""


def clinical(method, path):
    """Whether this route can reach a patient's record at all."""
    if (method, path) in NO_RECORD_DATA:
        return False
    # Account and session management. These reach the caller's own account,
    # which `current_user` already resolved from their own token.
    return not path.startswith("/api/auth/")


PATIENT_ROUTES = sorted((m, p) for m, p, _ in routes() if "{patient_id}" in p)


# --- the route table ------------------------------------------------------------

def test_every_route_naming_a_patient_declares_the_gate():
    """The narrowest and least arguable version: if the path says `patient_id`,
    the gate is what resolves it."""
    ungated = [f"{m} {p}" for m, p, r in routes() if "{patient_id}" in p and not gate_of(r)]
    assert not ungated, f"these take a patient id without require_patient: {ungated}"


def test_no_route_reaches_a_record_without_the_gate():
    """The one that catches tomorrow's route. A route that names a document or
    an observation instead of a patient must go through `repo.py`, which
    resolves the patient and passes it through the same gate."""
    unscoped = [
        f"{m} {p}" for m, p, r in routes()
        if clinical(m, p) and not gate_of(r) and "repo." not in source(r.endpoint)
    ]
    assert not unscoped, (
        "these reach records without the gate. Either route them through it, or "
        f"add them to NO_RECORD_DATA with the reason they need none: {unscoped}"
    )


def test_no_write_is_gated_at_viewer():
    """Viewer is the read-only role. A write route that lets a viewer through
    is a permission bug, whatever the handler does next."""
    loose = [
        f"{m} {p}" for m, p, r in routes()
        if m in ("POST", "PATCH", "DELETE") and (g := gate_of(r)) and g[0] == access.CAN_READ
    ]
    assert not loose, f"these change a record but admit viewers: {loose}"


@pytest.mark.parametrize("method,path", sorted(NO_RECORD_DATA))
def test_the_allowlist_has_no_stale_entries(method, path):
    """An exemption for a route that no longer exists, or that has since been
    scoped properly, is a lie left where the next reader will trust it."""
    live = {(m, p) for m, p, _ in routes()}
    assert (method, path) in live, f"{method} {path} is exempted but does not exist"


def test_the_allowlist_stays_small_enough_to_read():
    """Not a real limit, a tripwire. If this needs raising, the choke point has
    stopped being a choke point and that is worth noticing deliberately."""
    assert len(NO_RECORD_DATA) <= 8


# --- every patient route, driven ----------------------------------------------

async def _co_owned_record(client):
    """An owner's record, a second owner who did not create it, and a stranger."""
    owner = await signup(client, "owner@example.com")
    co_owner = await signup(client, "co@example.com")
    stranger = await signup(client, "stranger@example.com")
    pid = (await client.post("/api/patients", headers=owner,
                             json={"display_name": "Gated"})).json()["id"]
    co = await User.find_one(User.email == "co@example.com")
    await access.grant(co.id, PydanticObjectId(pid), "owner")
    return owner, co_owner, stranger, pid


def _url(path: str, pid: str) -> str:
    # Any other id in the path is a fresh one: the gate runs before the handler
    # looks it up, which is the order being checked.
    other = str(PydanticObjectId())
    return (path.replace("{patient_id}", pid).replace("{invite_id}", other)
            .replace("{user_id}", other))


@pytest.mark.parametrize("method,path", PATIENT_ROUTES)
async def test_the_gate_checks_reach_second_factor_and_audit(client, method, path):
    owner, co_owner, stranger, pid = await _co_owned_record(client)
    route = next(r for m, p, r in routes() if (m, p) == (method, path))
    _, action, resource = gate_of(route)
    url = _url(path, pid)

    # Reach: someone with no grant cannot tell the record exists.
    r = await client.request(method, url, headers=stranger)
    assert r.status_code == 404, f"{method} {path} answered {r.status_code} to a stranger"

    # Audit: the owner's call is recorded against the record, whatever the
    # handler then makes of the (empty) request.
    me = await User.find_one(User.email == "owner@example.com")
    before = await AuditEntry.find(AuditEntry.patient_id == PydanticObjectId(pid)).count()
    await client.request(method, url, headers=owner)
    entry = await AuditEntry.find_one(
        AuditEntry.patient_id == PydanticObjectId(pid), AuditEntry.actor_id == me.id,
        AuditEntry.action == action, AuditEntry.resource == resource,
    )
    after = await AuditEntry.find(AuditEntry.patient_id == PydanticObjectId(pid)).count()
    assert entry is not None and after > before, f"{method} {path} left no audit entry"

    # Second factor: an owner who did not create the record, past the grace
    # period, is refused with the marker that keeps their session alive.
    co = await User.find_one(User.email == "co@example.com")
    co.mfa_required_since = utcnow() - timedelta(days=settings.mfa_grace_days + 1)
    await co.save()
    r = await client.request(method, url, headers=co_owner)
    assert r.status_code == 403, f"{method} {path} answered {r.status_code} past the deadline"
    assert r.headers.get("x-credential-valid") == "1"


async def test_the_list_withholds_a_shared_record_until_the_second_factor(client):
    """The list used to return decrypted dates of birth for every shared record
    with no second-factor check at all."""
    owner, co_owner, _, pid = await _co_owned_record(client)
    await client.patch(f"/api/patients/{pid}", headers=owner,
                       json={"display_name": "Gated", "dob": "1980-01-02", "mrn": "M-1"})
    own = (await client.post("/api/patients", headers=co_owner,
                             json={"display_name": "Own", "dob": "1990-05-06"})).json()["id"]

    rows = {p["id"]: p for p in (await client.get("/api/patients", headers=co_owner)).json()}
    assert rows[pid]["dob"] == "1980-01-02" and rows[pid]["locked"] is False  # inside grace

    co = await User.find_one(User.email == "co@example.com")
    co.mfa_required_since = utcnow() - timedelta(days=settings.mfa_grace_days + 1)
    await co.save()

    rows = {p["id"]: p for p in (await client.get("/api/patients", headers=co_owner)).json()}
    assert rows[pid]["locked"] is True
    assert rows[pid]["dob"] is None and rows[pid]["mrn"] is None
    assert rows[pid]["display_name"] == "Gated"   # still listed, so it can be unlocked
    # Their own record is never gated by a policy about somebody else's.
    assert rows[own]["locked"] is False and rows[own]["dob"] == "1990-05-06"


async def test_the_list_records_every_record_it_names(client):
    _, co_owner, _, pid = await _co_owned_record(client)
    co = await User.find_one(User.email == "co@example.com")
    await client.get("/api/patients", headers=co_owner)
    entry = await AuditEntry.find_one(
        AuditEntry.patient_id == PydanticObjectId(pid), AuditEntry.actor_id == co.id,
        AuditEntry.action == "list", AuditEntry.resource == "patient",
    )
    assert entry is not None
