"""Reading an untrusted PDF in a separate, bounded process.

A PDF is input to a large parser, and pdfplumber decompresses every stream it
touches in memory: a few hundred kilobytes of Flate can expand to gigabytes.
Parsed in the worker's own process, which on Render is the API's process, one
upload could stall the event loop every request shares and take the memory
they all need. So the parse runs in a child process:

* its memory is capped with RLIMIT_DATA, which bounds what the parser and the
  decompressor can allocate (enforced on Linux, where production runs; macOS
  refuses the limit, so on a Mac only the deadline applies);
* its CPU is capped with RLIMIT_CPU, a backstop should the parent die;
* the parent enforces a wall-clock deadline and kills it when it passes;
* it inherits no environment, so a parser exploit finds no keys in it.

The child speaks over pipes: the PDF on stdin, the result as JSON on stdout,
and on failure one line on stderr with a distinct exit code.

    python -m app.pipeline.sandbox MEMORY_MB CPU_SECONDS < report.pdf
"""

import asyncio
import contextlib
import json
import os
import resource
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from app.pipeline.extract import ExtractResult, RawRow, UnreadablePDFError, extract

# The backend root, so `-m app.pipeline.sandbox` resolves whatever the caller's
# working directory is.
_ROOT = Path(__file__).resolve().parents[2]

EXIT_UNREADABLE = 2
EXIT_MEMORY = 3


class ExtractionLimitError(Exception):
    """The parse ran out of memory or time, or the parser process died."""


async def extract_isolated(pdf: bytes, memory_mb: int, timeout_s: float) -> ExtractResult:
    """Extract rows from `pdf` in a child process bounded by memory and time.

    Raises UnreadablePDFError for a file no parser can read, and
    ExtractionLimitError when a limit stops the parse.
    """
    proc = await asyncio.create_subprocess_exec(
        # -E -s: ignore PYTHON* variables and the user site. Not -I, which would
        # also drop the working directory that `-m` imports `app` from.
        sys.executable, "-E", "-s", "-m", "app.pipeline.sandbox",
        str(memory_mb), str(int(timeout_s) + 5),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, cwd=_ROOT,
        env={"PATH": os.environ.get("PATH", "")},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(pdf), timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise ExtractionLimitError(
            f"reading this PDF took longer than {timeout_s:g} seconds") from None

    reason = err.decode(errors="replace").strip()[:300]
    if proc.returncode == 0:
        return _decode(json.loads(out))
    if proc.returncode == EXIT_UNREADABLE:
        raise UnreadablePDFError(reason)
    if proc.returncode == EXIT_MEMORY:
        raise ExtractionLimitError(f"reading this PDF needed more than {memory_mb} MB")
    raise ExtractionLimitError(f"the PDF parser stopped (exit {proc.returncode})")


def _encode(result: ExtractResult) -> str:
    return json.dumps(asdict(result), default=datetime.isoformat)


def _decode(data: dict) -> ExtractResult:
    rows = [RawRow(**r) for r in data.pop("rows")]
    collected = data.pop("collected_at")
    return ExtractResult(
        rows=rows,
        collected_at=datetime.fromisoformat(collected) if collected else None,
        **data,
    )


def _child(memory_mb: int, cpu_seconds: int) -> None:
    memory = memory_mb * 1024 * 1024
    # macOS refuses this outright; Linux, where production runs, enforces it.
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_DATA, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    try:
        result = extract(sys.stdin.buffer.read())
    except Exception as exc:  # noqa: BLE001 - reported by type, never as a traceback that may quote the file
        if _out_of_memory(exc):
            sys.exit(EXIT_MEMORY)
        sys.stderr.write(f"{type(exc).__name__}: {exc}"[:300])
        sys.exit(EXIT_UNREADABLE)
    sys.stdout.write(_encode(result))


def _out_of_memory(exc: BaseException | None) -> bool:
    """Report whether the memory cap stopped the parse, however the error was wrapped.

    pdfplumber re-raises every error from pdfminer, MemoryError included, as
    its own `PdfminerException`, so a stream too large to inflate under the cap
    arrives wrapped rather than bare. The original stays on the chain.
    """
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, MemoryError):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


if __name__ == "__main__":
    _child(int(sys.argv[1]), int(sys.argv[2]))
