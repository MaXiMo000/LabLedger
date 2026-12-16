import hashlib
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile, status
from pydantic import BaseModel

from app import access, blobs, repo
from app.config import settings
from app.deps import current_user
from app.models.document import DocStatus, DocumentMeta, LabDocument
from app.models.observation import Observation
from app.models.patient import Patient
from app.models.user import User, utcnow
from app.ratelimit import limiter
from app.throttle import guard_queue_depth, guard_storage, storage_used
from app.tidewatch_metrics import track

router = APIRouter(prefix="/api/documents", tags=["documents"])

PDF_MAGIC = b"%PDF-"


class DocumentOut(BaseModel):
    """Document metadata. Carries no clinical content."""

    id: str
    filename: str
    status: DocStatus
    lab_name: str | None
    collected_at: datetime | None
    date_source: str
    page_count: int
    row_count: int
    size_bytes: int
    extraction_method: str | None
    error: str | None
    created_at: datetime
    # Set once the stored PDF has been disposed of. The client needs this to
    # explain why "open the original" is gone, instead of offering a link that
    # answers 410.
    blob_purged_at: datetime | None = None

    @classmethod
    def of(cls, d: LabDocument) -> "DocumentOut":
        """Project a stored document to its API shape."""
        return cls(id=str(d.id), filename=d.filename, status=d.status,
                   lab_name=d.lab_name, collected_at=d.collected_at,
                   date_source=d.date_source, page_count=d.page_count,
                   row_count=d.row_count, size_bytes=d.size_bytes,
                   extraction_method=d.extraction_method, error=d.error,
                   created_at=d.created_at, blob_purged_at=d.blob_purged_at)


class ObservationOut(BaseModel):
    """One result row with its raw form and its resolved mapping."""

    id: str
    raw_name: str
    raw_value: str
    raw_unit: str | None
    raw_ref_range: str | None
    raw_specimen: str | None
    raw_flag: str | None
    page: int
    loinc_code: str | None
    loinc_display: str | None
    stage: str
    confidence: float
    review_status: str

    @classmethod
    def of(cls, o: Observation) -> "ObservationOut":
        """Project a stored observation to its API shape."""
        return cls(id=str(o.id), raw_name=o.raw_name, raw_value=o.raw_value,
                   raw_unit=o.raw_unit, raw_ref_range=o.raw_ref_range,
                   raw_specimen=o.raw_specimen, raw_flag=o.raw_flag, page=o.page,
                   loinc_code=o.loinc_code, loinc_display=o.loinc_display,
                   stage=o.mapping.stage, confidence=o.mapping.confidence,
                   review_status=o.review_status)


class DocumentDetail(DocumentOut):
    """A document plus every row extracted from it."""

    observations: list[ObservationOut] = []


@router.post("/{patient_id}", response_model=DocumentOut,
             status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("30/hour")
async def upload(
    request: Request, file: UploadFile,
    patient: Patient = Depends(access.require_patient(access.CAN_UPLOAD, "create", "document")),
    user: User = Depends(current_user),
):
    """Accept a PDF for one patient, store it encrypted, and queue it."""
    # Checked before the body is read: refusing a 25 MB upload after receiving
    # it spends the bandwidth anyway.
    await guard_queue_depth(user)
    # Read once, used twice: refuse an account that is already full before
    # spending the bandwidth, then again below once the real size is known.
    used = await storage_used(user)
    guard_storage(used)
    # In chunks, stopping one byte past the cap: `BodyLimit` already bounds the
    # whole request, and this bounds the file itself without holding more of it.
    data = bytearray()
    while chunk := await file.read(1024 * 1024):
        data += chunk
        if len(data) > settings.max_upload_bytes:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"File exceeds {settings.max_upload_bytes // (1024*1024)} MB",
            )

    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Empty file")
    # Magic bytes, not the extension or the client-supplied content type: both
    # are attacker-controlled.
    if not data.startswith(PDF_MAGIC):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Not a PDF")

    digest = hashlib.sha256(data).hexdigest()
    if existing := await LabDocument.find_one(
        LabDocument.patient_id == patient.id, LabDocument.sha256 == digest
    ):
        return DocumentOut.of(existing)  # idempotent re-upload

    # After the dedup return, not before: re-sending a file already held stores
    # nothing, and refusing it for storage it would not consume would be a
    # confusing way to say "you already have this".
    guard_storage(used, len(data))

    doc = LabDocument(
        patient_id=patient.id,
        uploaded_by=user.id,
        filename=(file.filename or "upload.pdf")[:200],
        sha256=digest,
        size_bytes=len(data),
        blob_id=await blobs.put(data),
    )
    await doc.insert()

    pool = request.app.state.arq
    if pool is None:
        # Worker unreachable: the upload is still safely stored and can be
        # replayed. Never lose the file because a queue is down.
        doc.status = "queued"
        doc.error = "Worker unavailable; retry processing later"
        await doc.save()
    else:
        async with track("queue", "queue"):
            await pool.enqueue_job("process_document", str(doc.id))
    return DocumentOut.of(doc)


@router.get("/{patient_id}", response_model=list[DocumentOut])
async def list_documents(
    patient: Patient = Depends(access.require_patient(access.CAN_READ, "list", "document")),
    limit: int = 50,
):
    """List one patient's reports, newest first."""
    docs = await (
        LabDocument.find(LabDocument.patient_id == patient.id)
        .project(DocumentMeta).sort("-created_at").limit(min(limit, 200)).to_list()
    )
    return [DocumentOut.of(d) for d in docs]


@router.get("/item/{document_id}", response_model=DocumentDetail)
async def get_document(document_id: str, user: User = Depends(current_user)):
    """Return one document with all of its extracted rows."""
    doc = await repo.get_document(user, document_id)
    obs = await Observation.find(Observation.document_id == doc.id).sort("+page", "+line_no").to_list()
    return DocumentDetail(**DocumentOut.of(doc).model_dump(),
                          observations=[ObservationOut.of(o) for o in obs])


@router.get("/item/{document_id}/file")
async def get_file(document_id: str, user: User = Depends(current_user)):
    """Stream the decrypted PDF back to its owner."""
    # The stored PDF carries far more than the extracted rows; taking a copy of
    # it is the single most sensitive action in the API.
    doc = await repo.get_document(user, document_id, action="download")
    if doc.blob_id is None:
        # 410, not 404. The document is right here and its results are on the
        # chart; what is gone is the stored page, disposed of on schedule.
        # Answering "not found" would send someone hunting for a bug.
        raise HTTPException(
            status.HTTP_410_GONE,
            "The stored PDF for this report has been disposed of under the "
            "retention policy. Its results are unaffected.",
        )
    return Response(
        content=await blobs.get(doc.blob_id),
        media_type="application/pdf",
        headers={
            # inline+nosniff: the browser renders it, never treats it as script.
            "Content-Disposition": f'inline; filename="{doc.id}.pdf"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/item/{document_id}/reprocess", response_model=DocumentOut)
@limiter.limit("30/hour")
async def reprocess(request: Request, document_id: str, user: User = Depends(current_user)):
    """Re-queue a document, replacing its rows rather than duplicating them.

    Limited exactly as `upload` is, and it was not. This queues the same
    extraction job for less effort than uploading does — no file body, just an
    id — so it was the cheaper way to load the worker, and on Render that worker
    shares a process with the API.
    """
    doc = await repo.get_document(user, document_id, access.CAN_UPLOAD, "reprocess")
    if doc.blob_id is None:
        # Nothing left to extract from. Re-queueing would mark the document
        # failed a minute later, which looks like a bug rather than a policy.
        raise HTTPException(
            status.HTTP_410_GONE,
            "The stored PDF for this report has been disposed of, so it cannot "
            "be processed again. Upload it afresh if you still have it.",
        )
    await guard_queue_depth(user)
    doc.status, doc.error, doc.in_flight_since = "queued", None, utcnow()
    await doc.save()
    if pool := request.app.state.arq:
        async with track("queue", "queue"):
            await pool.enqueue_job("process_document", str(doc.id))
    return DocumentOut.of(doc)


@router.delete("/item/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: str, user: User = Depends(current_user)):
    """Delete a document and cascade to its observations."""
    doc = await repo.get_document(user, document_id, access.CAN_UPLOAD, "delete")
    await Observation.find(Observation.document_id == doc.id).delete()
    await doc.delete()
    await blobs.delete(doc.blob_id)  # last: a failure leaves an orphan file, not a dangling id
