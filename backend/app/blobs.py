"""Stored PDFs, kept in GridFS rather than inside the documents that describe them.

Mongo caps a document at 16 MB, so while the encrypted PDF lived on its
`LabDocument` the advertised 25 MB upload limit could never actually be
reached, and every query that loaded a document dragged the whole file along.
GridFS stores the file in 255 kB chunks in its own two collections; the
document keeps only the file's id.

The bytes are encrypted before they reach GridFS, exactly as they were before
they reached the document, and the GridFS filename carries nothing about the
report: a filename like `oncology_panel.pdf` is itself a diagnosis.
"""

import contextlib
import logging

from beanie import PydanticObjectId
from gridfs import AsyncGridFSBucket
from gridfs.errors import NoFile

from app.models.document import LabDocument
from app.security import decrypt_field, encrypt_field

logger = logging.getLogger("labledger.blobs")

BUCKET = "pdfs"


def _bucket() -> AsyncGridFSBucket:
    # The database Beanie was initialised with, so tests and the app agree.
    return AsyncGridFSBucket(LabDocument.get_pymongo_collection().database, bucket_name=BUCKET)


async def put(pdf: bytes) -> PydanticObjectId:
    """Encrypt and store one PDF. Returns its file id."""
    return PydanticObjectId(await _bucket().upload_from_stream("report", encrypt_field(pdf)))


async def get(file_id: PydanticObjectId) -> bytes:
    """Read and decrypt one stored PDF."""
    stream = await _bucket().open_download_stream(file_id)
    return decrypt_field(await stream.read())


async def delete(file_id: PydanticObjectId | None) -> None:
    """Delete one stored PDF. Missing is fine: the outcome is the same."""
    if file_id is not None:
        with contextlib.suppress(NoFile):
            await _bucket().delete(file_id)


async def move_inline_blobs() -> int:
    """Move PDFs still stored inside their documents into GridFS. Returns how many.

    For documents written before GridFS held them. Runs at startup and is a
    no-op once nothing is left to move. The file is stored before the
    document is touched, so a crash between the two leaves at worst an orphan
    file, never a lost one; and the document is only switched over if it still
    holds its inline copy, so two processes starting at once cannot both win.
    """
    documents = LabDocument.get_pymongo_collection()
    moved = 0
    async for raw in documents.find({"blob_enc": {"$exists": True}}, {"blob_enc": 1}):
        file_id = None
        if raw["blob_enc"] is not None:
            # Already ciphertext: stored as it is, not encrypted twice.
            file_id = await _bucket().upload_from_stream("report", raw["blob_enc"])
        switched = await documents.update_one(
            {"_id": raw["_id"], "blob_enc": {"$exists": True}},
            {"$set": {"blob_id": file_id}, "$unset": {"blob_enc": ""}},
        )
        if switched.modified_count:
            moved += file_id is not None
        elif file_id is not None:
            await _bucket().delete(file_id)  # another process moved it first
    if moved:
        logger.info("moved %d stored PDFs into GridFS", moved)
    return moved
