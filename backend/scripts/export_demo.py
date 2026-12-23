"""Write the public demo: the API's own answers for the six sample reports.

    python scripts/export_demo.py

The demo needs no server. The reports from make_sample_reports.py go through
the same `process_document` an upload does, with the model stage off, as on
any deployment without a key. Then the API is asked everything the app's
screens ask about that record, and the answers are saved:

    frontend/src/demo/data/api.json      every answer, by request
    frontend/src/demo/data/lines.json    three tests as printed and resolved
    frontend/src/demo/data/cascade.json  the landing page's sample names, resolved
    frontend/public/demo-files/          the reports themselves, and the record's
                                         FHIR export: files, fetched only when
                                         asked for

Identifiers are renumbered, and the time of the run becomes one fixed date, so
the same pipeline always writes the same files. tests/test_demo_export.py
builds them on every CI run and fails if the committed copies differ, so the
demo cannot drift from what the pipeline does. This script runs that test with
UPDATE_DEMO=1, which writes the files instead. It needs what the test suite
needs: a MongoDB with the LOINC table loaded (scripts/seed_loinc.py).
"""

import json
import os
import re
import secrets
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))

import seed_demo

from app.pipeline.mapping import resolve, should_force_review

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "frontend" / "src" / "demo" / "data"
# Not "demo": a folder of that name could answer for the /demo page itself.
FILES = ROOT / "frontend" / "public" / "demo-files"
FHIR = "record.fhir.json"
TEST = Path(__file__).resolve().parents[1] / "tests" / "test_demo_export.py"

# When the demo's uploads happened, as far as the demo says: the day after the
# last report. Anything the run itself stamps is moved here, whole days kept.
DEMO_NOW = datetime(2026, 1, 20, 9, 30, tzinfo=UTC)

# The tests the landing page plays with. The third lab prints each in another
# unit, so a chart of the printed numbers would be wrong for every one.
FEATURED = ("2345-7", "2160-0", "2276-4")

# Printed names the landing page follows through the cascade:
# (as printed, specimen, unit).
CASCADE = (
    ("FERRITIN, SERUM", "Serum", "ng/mL"),
    ("HGB", "Whole blood", "g/dL"),
    ("TSH", "Serum", "uIU/mL"),
    ("TBILI", "Serum", "mg/dL"),
)

TRAIL_CAP = 200  # what frontend/src/screens/Record.jsx asks for
HEADERS = {"User-Agent": "LabLedger demo"}


async def build(client) -> dict[Path, bytes]:
    """Create the record, ask the API about it, and return the demo's files.

    `client` reaches the app (an httpx client on its ASGI transport) and the
    database must hold the LOINC table and nothing else.
    """
    started = datetime.now(UTC)
    password = secrets.token_urlsafe(16)
    await seed_demo.create_record(password)
    r = await client.post("/api/auth/login", headers=HEADERS,
                          json={"email": seed_demo.EMAIL, "password": password})
    assert r.status_code == 200, r.text
    headers = {**HEADERS, "Authorization": f"Bearer {r.json()['access_token']}"}

    api, pdfs = await _ask(client, headers)
    pid = api["/patients"][0]["id"]
    fhir = f"/observations/{pid}/fhir"
    bundle = {
        "api": api,
        "fhir": api.pop(fhir),
        "files": {fhir: FHIR, **{path: name for path, (name, _) in pdfs.items()}},
        "lines": _lines(api, pid),
        "cascade": [await _resolved(*sample) for sample in CASCADE],
    }
    bundle = json.loads(_stable(json.dumps(bundle, ensure_ascii=False), started))

    out = {DATA / f"{part}.json": _pretty(bundle[part]) for part in ("lines", "cascade")}
    out[DATA / "api.json"] = _pretty({"answers": bundle["api"], "files": bundle["files"]})
    out[FILES / FHIR] = _pretty(bundle["fhir"])
    for name, data in pdfs.values():
        out[FILES / name] = data
    return out


async def _ask(client, headers) -> tuple[dict, dict]:
    """Every request the screens make for the record, and the API's answers.

    Returns the JSON answers by request, and the PDFs by request as
    (file name, bytes).
    """
    answers: dict[str, object] = {}

    async def get(path: str, **params):
        r = await client.get(f"/api{path}", headers=headers, params=params)
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"
        answers[f"{path}?{urlencode(sorted(params.items()))}" if params else path] = r.json()
        return r.json()

    pid = (await get("/patients"))[0]["id"]
    # What a visitor opens first, then the trail: it shows that visit, rather
    # than this export reading every answer below.
    tests = await get(f"/observations/{pid}/panels")
    await get(f"/observations/{pid}/derived")
    docs = await get(f"/documents/{pid}")
    queue = await get(f"/review/{pid}")
    await get(f"/review/{pid}/count")
    await get(f"/audit/patient/{pid}", limit=TRAIL_CAP)

    for path in ("/auth/me", "/auth/sessions", f"/patients/{pid}/access",
                 f"/patients/{pid}/invites", "/review/aliases", f"/observations/{pid}/fhir"):
        await get(path)
    for panel in ["all", *sorted({t["panel"] for t in tests})]:
        await get(f"/observations/{pid}/panel-trends", panel=panel)
    for test in tests:
        await get(f"/observations/{pid}/series", loinc=test["loinc_code"])

    pdfs: dict[str, tuple[str, bytes]] = {}
    for doc in docs:
        detail = await get(f"/documents/item/{doc['id']}")
        for row in detail["observations"]:
            await get(f"/observations/item/{row['id']}")
        r = await client.get(f"/api/documents/item/{doc['id']}/file", headers=headers)
        assert r.status_code == 200, r.text
        pdfs[f"/documents/item/{doc['id']}/file"] = (doc["filename"], r.content)

    # The search box answers from these: one real search per test the queue
    # proposes, which covers what a visitor would look for there.
    for word in sorted({_first_word(c["display"]) for i in queue for c in i["candidates"][:1]}):
        await get("/review/loinc/search", q=word)
    return answers, pdfs


def _first_word(display: str) -> str:
    return re.split(r"[\s\[(,.]", display, maxsplit=1)[0].lower()


def _lines(api: dict, pid: str) -> list[dict]:
    """The featured tests, every reading as printed and as resolved.

    A reading the cascade could not settle is included with its question and
    the candidates the review queue offers for it, which a person decides
    between. The band is the range most of the readings were printed with,
    converted like their values.
    """
    queue = api[f"/review/{pid}"]
    lines = []
    for code in FEATURED:
        series = api[f"/observations/{pid}/series?{urlencode({'loinc': code})}"]
        readings = [
            {**_printed(api, p["observation_id"]), "value": p["value"], "flag": p["flag"],
             "stage": p["stage"], "confidence": p["confidence"]}
            for p in series["points"]
        ]
        readings += [
            {**_printed(api, item["observation_id"]), "value": None, "flag": None,
             "stage": item["stage"], "confidence": item["confidence"], "question": item["reason"],
             "candidates": [{"code": c["loinc_code"], "display": c["display"]}
                            for c in item["candidates"][:2]]}
            for item in queue
            if (item["proposed_loinc"] or (item["candidates"] or [{}])[0].get("loinc_code")) == code
        ]
        readings.sort(key=lambda r: r["collected_at"])
        ranges = Counter((p["ref_low"], p["ref_high"]) for p in series["points"])
        low, high = ranges.most_common(1)[0][0] if ranges else (None, None)
        lines.append({"code": code, "display": series["display"], "unit": series["unit"],
                      "low": low, "high": high, "readings": readings})
    return lines


def _printed(api: dict, observation_id: str) -> dict:
    """One reading exactly as its report printed it, and how it was converted."""
    p = api[f"/observations/item/{observation_id}"]
    return {
        "observation_id": observation_id, "lab": p["lab_name"], "collected_at": p["collected_at"],
        "printed_name": p["raw_name"], "printed_value": p["raw_value"],
        "printed_unit": p["raw_unit"], "printed_range": p["raw_ref_range"],
        "factor": p["unit_conversion_factor"],
    }


async def _resolved(printed: str, specimen: str, unit: str) -> dict:
    """What the cascade decides for one printed name, as the landing page shows it."""
    m = await resolve(printed, unit, specimen.upper())
    return {
        "printed": printed, "specimen": specimen, "unit": unit, "stage": m.stage,
        "code": m.loinc_code, "display": m.loinc_display, "confidence": m.confidence,
        "review": m.loinc_code is None or should_force_review(m.stage, m.component),
    }


_OBJECT_ID = re.compile(r"(?<![0-9a-f])[0-9a-f]{24}(?![0-9a-f])")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?")


def _stable(text: str, started: datetime) -> str:
    """Take the run out of the text: its random identifiers and its clock.

    Each identifier is renumbered in order of first appearance, so references
    between answers still agree. A time at or after the run's start was stamped
    by the run, and moves to DEMO_NOW plus the same number of whole days, so a
    thirty-day expiry stays thirty days out. Times before it are the reports'
    own dates, and stay.
    """
    ids: dict[str, str] = {}
    text = _OBJECT_ID.sub(lambda m: ids.setdefault(m[0], f"{len(ids) + 1:024x}"), text)
    uuids: dict[str, str] = {}
    text = _UUID.sub(
        lambda m: uuids.setdefault(m[0], f"00000000-0000-4000-8000-{len(uuids) + 1:012x}"), text)

    def moved(m: re.Match) -> str:
        at = datetime.fromisoformat(m[0])
        at = at if at.tzinfo else at.replace(tzinfo=UTC)
        if at < started - timedelta(seconds=1):
            return m[0]
        days = round((at - started) / timedelta(days=1))
        return (DEMO_NOW + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    return _STAMP.sub(moved, text)


def _pretty(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode()


def write(files: dict[Path, bytes]) -> None:
    """Replace the committed demo with `files`, removing any it no longer has."""
    for old in FILES.glob("*"):
        if old not in files:
            old.unlink()
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def stale(files: dict[Path, bytes]) -> list[str]:
    """The committed demo files that differ from `files`, by name."""
    committed = {*DATA.glob("*.json"), *FILES.glob("*")}
    return sorted(str(p.relative_to(ROOT)) for p in committed | files.keys()
                  if not p.exists() or p not in files or p.read_bytes() != files[p])


if __name__ == "__main__":
    import pytest

    os.environ["UPDATE_DEMO"] = "1"
    sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", str(TEST)]))
