from datetime import datetime
from typing import Annotated, ClassVar, Literal

import pymongo
from beanie import Document, Indexed, PydanticObjectId
from pydantic import Field
from pymongo import IndexModel

from app.models.user import utcnow

# Read actions are recorded as well as writes. HIPAA §164.312(b) requires
# recording access to ePHI, and access means looking — most real breaches are
# somebody reading a record they had no business opening.
AuditAction = Literal[
    "read", "list", "download",
    "create", "update", "delete",
    "confirm", "reject", "reprocess",
    "sign_in", "sign_out", "sign_in_failed",
]

ResourceType = Literal[
    "document", "observation", "alias", "series", "review", "account", "session",
    # The attention view reads every observation a patient has, so it is worth
    # distinguishing in the trail from a single-analyte series read.
    "attention",
    # The record itself (demographics, export), who can reach it, the offers of
    # access to it, and its own trail: reading who looked is also a look.
    "patient", "access", "invite", "audit",
]


class AuditEntry(Document):
    """One recorded touch of clinical data.

    Append-only by construction: nothing in the application updates or deletes
    an entry, and no route exposes either operation. And tamper-evident: each
    entry carries a keyed hash of itself and of the entry before it
    (`app/audit.py`), so an entry altered or removed in the database breaks the
    chain at that point. A log that can be edited unnoticed is evidence of
    nothing.

    Contains identifiers and actions, never content. No test name, no value, no
    filename — the same rule the application logs follow, for the same reason:
    an audit trail that leaks the data it protects is a second copy of the
    problem.
    """

    actor_id: Annotated[PydanticObjectId, Indexed()]
    actor_email: str  # denormalised: the entry must stay readable if the account goes

    # The record touched. None for account-level events (sign-in, sessions).
    patient_id: PydanticObjectId | None = None

    action: AuditAction
    resource: ResourceType
    resource_id: str | None = None

    # Enough to recognise an unusual access pattern, and no more.
    ip: str | None = None
    user_agent: str | None = None

    at: datetime = Field(default_factory=utcnow)

    # The chain. `seq` orders the entries and is unique, so two writers cannot
    # both claim the next place; `hash` covers this entry and `prev_hash`.
    # Entries written before the chain existed carry none of the three.
    seq: int | None = None
    prev_hash: str | None = None
    hash: str | None = None

    class Settings:
        name = "audit"
        indexes: ClassVar = [
            IndexModel([("seq", pymongo.DESCENDING)], unique=True,
                       partialFilterExpression={"seq": {"$type": "number"}}),
            [("patient_id", pymongo.ASCENDING), ("at", pymongo.DESCENDING)],
            [("actor_id", pymongo.ASCENDING), ("at", pymongo.DESCENDING)],
            [("resource", pymongo.ASCENDING), ("resource_id", pymongo.ASCENDING)],
        ]
