"""Reaching a record by the id of something inside it.

Routes that name a patient declare `access.require_patient`. Routes that name a
document or an observation cannot: the caller never says whose it is. These
resolve the owning patient first and then pass it through the same gate, so an
id-addressed route gets the same reach check, second factor and audit entry as
one that names the patient.

A record the caller cannot reach answers 404, identical to one that does not
exist.
"""

from beanie import PydanticObjectId
from bson.errors import InvalidId
from fastapi import HTTPException, status

from app import access
from app.models.audit import AuditAction
from app.models.document import LabDocument
from app.models.observation import Observation
from app.models.patient import Role
from app.models.user import User


def _oid(value: str, what: str) -> PydanticObjectId:
    try:
        return PydanticObjectId(value)
    except (InvalidId, TypeError):
        # A malformed id is indistinguishable from a non-existent one, by design.
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{what} not found") from None


async def get_document(
    user: User, document_id: str, minimum: Role = access.CAN_READ,
    action: AuditAction = "read",
) -> LabDocument:
    """Fetch one document the user may reach, recording the access."""
    doc = await LabDocument.get(_oid(document_id, "Document"))
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    await access.require(user, doc.patient_id, minimum, action, "document", doc.id)
    return doc


async def get_observation(
    user: User, observation_id: str, minimum: Role = access.CAN_READ,
    action: AuditAction = "read",
) -> Observation:
    """Fetch one observation the user may reach, recording the access."""
    obs = await Observation.get(_oid(observation_id, "Observation"))
    if obs is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Observation not found")
    await access.require(user, obs.patient_id, minimum, action, "observation", obs.id)
    return obs
