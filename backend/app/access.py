"""Resolving what a user may do with a patient's record.

One gate decides it, and every route goes through that gate. The alternative —
each handler checking roles itself — produces a permission matrix that is
implicit, untestable, and wrong in exactly one place.

The gate does three things, always together and always in this order: it
resolves the caller's reach at the role the action needs, enforces the second
factor on records shared with them, and writes the audit entry. Splitting them
is how the patient list once returned decrypted dates of birth for every shared
record with neither of the last two. The entry is written when access is
granted, before the handler runs: it records that the record was reached for
that purpose, so a change that then fails validation still appears, which is
the safe direction for a trail to be wrong in.

The failure mode is always **404, never 403**. Telling a caller "you lack
permission for patient 6a80…" confirms that patient exists, which is itself a
disclosure: in a small clinic, knowing a particular person has a record is
sometimes the whole secret. An unreachable patient is indistinguishable from a
non-existent one. The second factor is the one exception, explained at
`_mfa_wall`.
"""

import re
from datetime import datetime, timedelta

from beanie import PydanticObjectId
from bson.errors import InvalidId
from fastapi import Depends, HTTPException, Request, status

from app.audit import record
from app.config import settings
from app.deps import current_user
from app.models.audit import AuditAction, ResourceType
from app.models.patient import RANK, Access, Patient, Role
from app.models.user import User, utcnow

# What each action needs. Named here rather than inline at call sites, so the
# permission model can be read in one place.
CAN_READ: Role = "viewer"
CAN_UPLOAD: Role = "nurse"
# Confirming a mapping decides what a number *is*, which is a clinical
# judgement — the same reasoning that routes critical analytes to a human
# rather than trusting a confident score.
CAN_CONFIRM: Role = "clinician"
CAN_MANAGE: Role = "owner"


def _oid(value: str) -> PydanticObjectId:
    try:
        return PydanticObjectId(value)
    except (InvalidId, TypeError):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Patient not found") from None


def live() -> dict:
    """Return the filter for a grant that is in force right now.

    One definition, used by every query that asks "can they reach it" — the
    alternative is five call sites that each remember `revoked_at` and four
    that remember expiry, and the one that forgets is a grant that outlives
    the shift it was issued for.
    """
    return {
        "revoked_at": None,
        "$or": [{"expires_at": None}, {"expires_at": {"$gt": utcnow()}}],
    }


async def live_grants(user: User) -> list[Access]:
    """Every grant this user currently holds."""
    return await Access.find(Access.user_id == user.id, live()).to_list()


async def role_for(user: User, patient_id: PydanticObjectId) -> Role | None:
    """Return this user's active role on this patient, or None."""
    grant = await Access.find_one(
        Access.user_id == user.id,
        Access.patient_id == patient_id,
        live(),
    )
    return grant.role if grant else None


async def require(
    user: User, patient_id, minimum: Role, action: AuditAction,
    resource: ResourceType, resource_id=None,
) -> Patient:
    """Pass the gate: reach at `minimum`, the second factor, then the entry.

    Returns the patient so callers do not fetch it twice. The action is not
    optional, so there is no way to reach a record without saying why.
    """
    pid = _oid(str(patient_id))
    role = await role_for(user, pid)
    if role is None or RANK[role] < RANK[minimum]:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Patient not found")
    patient = await Patient.get(pid)
    if patient is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Patient not found")
    if await _second_factor_due(user, patient):
        raise _mfa_wall()
    await record(action, resource, resource_id, patient_id=patient.id, actor=user)
    return patient


# What a request parameter must look like to be copied into the trail: an object
# id, a LOINC code or a panel key. The gate runs before the route validates its
# parameters, so anything else is the caller's free text, and the trail holds
# identifiers only.
_IDENTIFIER = re.compile(r"[0-9a-f]{24}|\d{1,7}-\d|[a-z][a-z_]{0,31}")


def require_patient(
    minimum: Role = CAN_READ,
    action: AuditAction = "read",
    resource: ResourceType = "patient",
    resource_param: str | None = None,
):
    """Return the dependency every route under `/{patient_id}` declares.

    `resource_param` names a path or query parameter that says more precisely
    what was touched (a LOINC code, an invitation) for the audit entry. It is
    recorded only if it looks like an identifier.
    """

    async def gate(
        patient_id: str, request: Request, user: User = Depends(current_user)
    ) -> Patient:
        detail = None
        if resource_param:
            detail = (request.path_params.get(resource_param)
                      or request.query_params.get(resource_param))
        return await require(user, patient_id, minimum, action, resource,
                             detail if detail and _IDENTIFIER.fullmatch(detail) else None)

    # Read by tests/test_choke_point.py, which walks every route's dependencies.
    gate.choke_point = (minimum, action, resource)
    return gate


async def reachable_patients(user: User) -> list[tuple[Patient, Role, bool]]:
    """Every record this user can reach now, as (patient, role, locked).

    The list's version of the gate. `locked` means the second factor is due on
    that record: it is still listed, so its holder can see what enrolling will
    restore, but the caller withholds everything the single-record route would
    refuse. Each record listed is recorded, because a list that names patients
    is a read of each of them.
    """
    roles = {g.patient_id: g.role for g in await live_grants(user)}
    if not roles:
        return []
    patients = await Patient.find({"_id": {"$in": list(roles)}}).to_list()
    out = [(p, roles[p.id], await _second_factor_due(user, p)) for p in patients]
    for p in patients:
        await record("list", "patient", patient_id=p.id, actor=user)
    return out


async def patient_ids_at(user: User, minimum: Role) -> list[PydanticObjectId]:
    """Every record this user holds a live grant on at `minimum` or above.

    For finding what work spans, never for returning it: a caller that goes on
    to read or change one of these records passes it through `require` first.
    """
    return [g.patient_id for g in await live_grants(user)
            if RANK[g.role] >= RANK[minimum]]


async def _second_factor_due(user: User, patient: Patient) -> bool:
    """Report whether this account must enrol before reaching this record.

    The clock starts at the first such access rather than at the grant, so
    switching the policy on does not lock out every existing grant at once. The
    write happens once per account, ever.
    """
    grace = settings.mfa_grace_days
    if not grace or user.mfa_enabled or patient.created_by == user.id:
        return False

    if user.mfa_required_since is None:
        user.mfa_required_since = utcnow()
        await user.save()
        return False

    return utcnow() - user.mfa_required_since > timedelta(days=grace)


def _mfa_wall() -> HTTPException:
    """Refuse a shared record until the second factor is on.

    Deliberately **403, not 404**, and the one place that rule is inverted.
    Everywhere else a refusal must not confirm the record exists — but this
    caller already has a live grant and has been reading the record for days.
    Hiding it now would read as data loss, and the person would go looking for
    a bug instead of opening the screen the message names.
    """
    return HTTPException(
        status.HTTP_403_FORBIDDEN,
        "Two-factor authentication is required to open a record shared with "
        "you. Turn it on under Security.",
        # The credential is fine; the *action* is refused. `deps` raises 403
        # for a token that cannot be used at all, and the client drops the
        # session on that — correctly. Without this marker it would drop the
        # session here too, signing the caller out of the Security screen
        # this message just told them to open, which is the exact lockout
        # the grace period exists to avoid.
        headers={"X-Credential-Valid": "1"},
    )


async def reaches_others(user: User) -> bool:
    """Report whether this account can reach a record it did not create.

    The single definition of "needs a second factor". `_second_factor_due`
    asks the same question one patient at a time; if the prompt used a
    different rule — say, a count of grants — an account could sit silently
    below the prompt while the deadline it is never warned about arrives.
    """
    ids = [g.patient_id for g in await live_grants(user)]
    if not ids:
        return False
    return await Patient.find(
        {"_id": {"$in": ids}, "created_by": {"$ne": user.id}}
    ).count() > 0


async def last_owner(patient_id: PydanticObjectId, user_id: PydanticObjectId) -> bool:
    """Report whether this user is the only live owner of this record."""
    owners = await Access.find(
        Access.patient_id == patient_id, Access.role == "owner", live()
    ).to_list()
    return len(owners) == 1 and owners[0].user_id == user_id


async def grant(
    user_id: PydanticObjectId,
    patient_id: PydanticObjectId,
    role: Role,
    granted_by: PydanticObjectId | None = None,
    expires_at: datetime | None = None,
) -> Access:
    """Give a user access, or update the role if a live grant already exists.

    A record must always have a live owner. That was enforced on revocation and
    nowhere else, so the same record could be orphaned through the other door —
    by *demoting* its last owner instead of removing them. Both paths reduce
    the owner count, so the invariant belongs here, where the count changes,
    rather than at one of the two call sites that can change it.
    """
    existing = await Access.find_one(
        Access.user_id == user_id,
        Access.patient_id == patient_id,
        live(),
    )
    if existing:
        if (
            existing.role == "owner"
            and role != "owner"
            and await last_owner(patient_id, user_id)
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This is the only owner. Make someone else an owner first.",
            )
        existing.role = role
        existing.expires_at = expires_at
        await existing.save()
        return existing
    access = Access(
        user_id=user_id, patient_id=patient_id, role=role,
        granted_by=granted_by, expires_at=expires_at,
    )
    await access.insert()
    return access
