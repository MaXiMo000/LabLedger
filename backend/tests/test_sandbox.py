"""Parsing an untrusted PDF in a bounded child process.

The parse used to run in the worker's own process, which on Render is the
API's: one hostile file could stall every request and take the memory they
share. These pin the properties that replaced that: the child's answer is the
same as an in-process parse, a file that is not a PDF fails with a reason, a
parse past its deadline is killed, and (on Linux, where the limit is enforced)
a decompression bomb is stopped by the memory cap rather than by the machine.
"""

import sys
import zlib
from pathlib import Path

import pytest

from app.config import settings
from app.models.document import LabDocument
from app.pipeline.extract import UnreadablePDFError, extract
from app.pipeline.sandbox import ExtractionLimitError, _out_of_memory, extract_isolated
from app.worker import process_document

pytestmark = pytest.mark.asyncio

FIXTURE = Path(__file__).parent / "fixtures" / "quest_style.pdf"


def bomb(expands_to_mb: int) -> bytes:
    """A valid one-page PDF whose content stream inflates to `expands_to_mb`.

    Built a megabyte at a time, so making it costs this process almost nothing:
    the whole point is that only the parser ever holds the inflated bytes.
    """
    z = zlib.compressobj(9)
    stream = b"".join(z.compress(b" " * (1 << 20)) for _ in range(expands_to_mb)) + z.flush()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


async def test_the_child_reads_a_report_exactly_as_the_parser_does():
    pdf = FIXTURE.read_bytes()
    assert await extract_isolated(pdf, 256, 60) == extract(pdf)


async def test_a_file_that_is_not_a_pdf_fails_with_its_reason():
    with pytest.raises(UnreadablePDFError, match="cannot open PDF"):
        await extract_isolated(b"%PDF-1.4 and then nothing", 256, 60)


async def test_a_parse_past_its_deadline_is_stopped():
    with pytest.raises(ExtractionLimitError, match="took longer than"):
        await extract_isolated(FIXTURE.read_bytes(), 256, 0.01)


async def test_a_small_bomb_is_still_a_valid_pdf():
    """Keeps the bomb below honest: it is a real PDF whose stream is inflated."""
    result = await extract_isolated(bomb(8), 256, 60)
    assert result.page_count == 1 and result.rows == []


async def test_the_cap_is_recognised_through_the_parsers_wrapper():
    """pdfplumber re-raises pdfminer's errors, MemoryError included, as its own
    PdfminerException. That is how the cap first surfaced on Linux, and it was
    reported as an unreadable file. Runs everywhere, unlike the bomb below."""
    from pdfplumber.utils.exceptions import PdfminerException

    try:
        try:
            raise MemoryError("Unable to allocate output buffer.")
        except Exception as e:  # noqa: BLE001 - mirrors pdfplumber's own handler
            raise PdfminerException(e)  # noqa: B904 - chained implicitly, as pdfplumber does
    except PdfminerException as wrapped:
        assert _out_of_memory(wrapped)
    assert not _out_of_memory(PdfminerException(ValueError("cannot read")))


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_DATA is enforced on Linux only")
async def test_a_decompression_bomb_hits_the_memory_cap():
    with pytest.raises(ExtractionLimitError, match="needed more than 128 MB"):
        await extract_isolated(bomb(1024), 128, 120)


async def test_a_parse_stopped_by_a_limit_fails_the_document_with_a_reason(
    client, account, monkeypatch,
):
    h, pid = account
    doc_id = (await client.post(f"/api/documents/{pid}", headers=h,
              files={"file": ("q.pdf", FIXTURE.read_bytes(), "application/pdf")})).json()["id"]
    monkeypatch.setattr(settings, "extract_timeout_s", 0.01)

    assert await process_document({}, doc_id) == "failed"
    doc = await LabDocument.get(doc_id)
    assert doc.status == "failed"
    assert doc.error == "reading this PDF took longer than 0.01 seconds"
