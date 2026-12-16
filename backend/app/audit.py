"""Recording who touched what, on a chain that shows tampering.

Three rules shape this module.

**It is called from the gate, not from handlers.** `access.require` is the
single choke point every piece of clinical data passes through, and it records
the access in the same step as it allows it. The thirty-first handler someone
adds is audited whether or not they remembered to, and a log with gaps is worse
than no log because it implies a completeness it does not have.

**It fails closed, and it is chained.** An access that cannot be recorded is
refused. Every entry carries a keyed hash of itself and of the entry before it,
so altering or removing an entry in the database breaks the chain where it
happened; `verify_chain` (and `scripts/verify_audit.py`) finds the place.

**Request context arrives by ContextVar, not by argument.** The alternative is
threading `Request` down through the repository into every call site, which
makes the audit boundary something callers can forget or bypass. Middleware
sets it once per request; anything running inside that request can record.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import weakref
from contextvars import ContextVar
from datetime import UTC

from beanie import PydanticObjectId
from fastapi import HTTPException, status
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.config import settings
from app.models.audit import AuditEntry
from app.models.user import utcnow

logger = logging.getLogger("labledger.audit")

GENESIS = "0" * 64
CHAINED = {"seq": {"$type": "number"}}
# Retries when another process takes the next place first. Within one process
# writers queue on `_write_lock` instead, so they never race each other.
CHAIN_ATTEMPTS = 8
UNRECORDED = "This access could not be recorded, so it was not allowed. Try again."


class _Ctx:
    __slots__ = ("actor_email", "actor_id", "ip", "user_agent")

    def __init__(self, actor_id=None, actor_email="", ip=None, user_agent=None):
        self.actor_id = actor_id
        self.actor_email = actor_email
        self.ip = ip
        self.user_agent = user_agent


_ctx: ContextVar[_Ctx | None] = ContextVar("audit_ctx", default=None)


def _current() -> _Ctx:
    """Never share one mutable default across contexts: build per context."""
    return _ctx.get() or _Ctx()


def set_request_context(ip: str | None, user_agent: str | None) -> None:
    """Open the audit context. Called once per request, before the route runs."""
    cur = _current()
    _ctx.set(_Ctx(cur.actor_id, cur.actor_email, ip, user_agent))


def set_actor(user) -> None:
    """Attach the caller. Called by the auth dependency once identity is known."""
    cur = _current()
    _ctx.set(_Ctx(user.id, user.email, cur.ip, cur.user_agent))


async def record(
    action: str,
    resource: str,
    resource_id: str | None = None,
    patient_id: PydanticObjectId | None = None,
    actor=None,
) -> None:
    """Write one entry onto the chain, or refuse the request.

    Awaited, not fired and forgotten, and **fails closed**: an access the log
    could not record is answered 503 instead of being served. The gate in
    `access.py` records before a handler runs, so nothing from a record leaves
    unrecorded. Losing the trail quietly would be worse than a refused read:
    a log with gaps implies a completeness it does not have.

    The entry takes the place after the current head. Writers in this process
    take turns; if another process took that place first, the unique `seq`
    index refuses this insert and it chains onto theirs instead, so concurrent
    writers still form one line.
    """
    ctx = _current()
    actor_id = actor.id if actor is not None else ctx.actor_id
    actor_email = actor.email if actor is not None else ctx.actor_email

    if actor_id is None:
        return  # nothing to attribute; anonymous routes touch no clinical data

    now = utcnow()
    for _ in range(CHAIN_ATTEMPTS):
        try:
            async with _write_lock():
                await _append(AuditEntry(
                    actor_id=actor_id,
                    actor_email=actor_email,
                    patient_id=patient_id,
                    action=action,
                    resource=resource,
                    resource_id=str(resource_id) if resource_id else None,
                    ip=ctx.ip,
                    user_agent=(ctx.user_agent or "")[:300] or None,
                    # Milliseconds, which is what Mongo keeps, so the hash of
                    # the stored entry is the hash of this one.
                    at=now.replace(microsecond=now.microsecond // 1000 * 1000),
                ))
            return
        except DuplicateKeyError:
            continue  # another process took this place: chain onto theirs
        except PyMongoError as exc:
            logger.error("AUDIT WRITE FAILED action=%s resource=%s actor=%s: %s",
                         action, resource, actor_id, type(exc).__name__)
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNRECORDED) from None
    logger.error("AUDIT CHAIN CONTENDED action=%s resource=%s actor=%s",
                 action, resource, actor_id)
    raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNRECORDED)


async def _append(entry: AuditEntry) -> None:
    """Link `entry` after the current head and insert it."""
    head = await AuditEntry.find(CHAINED).sort("-seq").first_or_none()
    entry.seq = head.seq + 1 if head else 1
    entry.prev_hash = head.hash if head else GENESIS
    entry.hash = digest(entry)
    await entry.insert()


_write_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)


def _write_lock() -> asyncio.Lock:
    # One per event loop: a lock that once waited is bound to its loop.
    return _write_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())


def digest(entry: AuditEntry) -> str:
    """Return the keyed hash of one entry and of its link to the entry before it."""
    body = json.dumps(
        [entry.seq, entry.prev_hash, str(entry.actor_id), entry.actor_email,
         str(entry.patient_id) if entry.patient_id else None, entry.action,
         entry.resource, entry.resource_id, entry.ip, entry.user_agent,
         entry.at.astimezone(UTC).isoformat(timespec="milliseconds")],
        separators=(",", ":"),
    )
    return hmac.new(_chain_key(), body.encode(), hashlib.sha256).hexdigest()


async def verify_chain() -> int | None:
    """Walk the chain in order. Return the `seq` of the first entry that fails, or None.

    An entry fails when it was altered (its hash no longer matches), when one
    before it was removed (its `seq` does not follow on), or when its link to
    the previous entry was rewritten. Removing entries from the very end is
    the one change a chain cannot show on its own.
    """
    expected, prev = 1, GENESIS
    async for entry in AuditEntry.find(CHAINED).sort("+seq"):
        if entry.seq != expected or entry.prev_hash != prev or entry.hash != digest(entry):
            return entry.seq
        expected, prev = entry.seq + 1, entry.hash
    return None


def _chain_key() -> bytes:
    # Keyed, so write access to the database alone cannot forge a valid chain.
    # Derived from the field key, which already must never change.
    return hashlib.sha256(b"labledger audit chain:" + settings.field_encryption_key.encode()).digest()
