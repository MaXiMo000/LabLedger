# LabLedger

[![ci](https://github.com/MaXiMo000/LabLedger/actions/workflows/ci.yml/badge.svg)](https://github.com/MaXiMo000/LabLedger/actions/workflows/ci.yml)

Upload a lab PDF from any laboratory. LabLedger reads the rows, resolves each
test to a **LOINC** code, converts the units, resolves the reference interval,
and charts the trend. Anything it is not certain about goes to a human, and
every confirmation makes the system more deterministic than it was.

The hard part is not the chart. It is that `FERRTN SER`, `Ferritin, Serum` and
`FERRITIN` are the same test printed three ways, that one lab reports it in
µg/L and another in ng/mL, and that being confidently wrong about either is
worse than admitting you do not know.

<p align="center"><img src="docs/results.png" alt="Results: twenty tests tracked, each resolved to a LOINC code and placed against its reference range" width="100%"></p>

<p align="center"><img src="docs/review.png" alt="Review queue: a loosely matched creatinine row waiting for a person to confirm its LOINC code" width="100%"></p>

## Try it

**[Open the demo](https://labledger-web.onrender.com/demo)**: no account, and
no server to wait for. It runs in your browser, on six generated reports from
three "labs" across three years. The third lab prints glucose in mmol/L and
creatinine in µmol/L, and both still land on the other labs' lines; its
`FERRTN SER` and the second lab's `Ferritin (S)` wait in Review, because the
app would not guess. Every value opens the trail behind it: the row as
printed, the code, the conversion, the range, and the stage that decided.

Nothing in it is a real person or result, and nothing in it can be changed.
What it shows is not a mock-up: it is the API's own answers for those
reports, saved with the site (see [the demo](#the-demo)).

To run the whole thing locally:

```bash
docker compose up --build
```

Then open <http://localhost:8080> and sign in as `demo@example.com` /
`labledger-demo-only`, which owns the same six reports, read by the pipeline
on first start. It listens on localhost only, generates its own keys, and has
no LLM key, so whatever the deterministic stages cannot settle is waiting in
Review. `docker compose down -v` removes it.

---

## What it does

### Reading a report

| | |
|---|---|
| **Extract** | `pdfplumber` over the page, table-aware, falling back to line parsing |
| **Map** | six-stage cascade from a confirmed alias to an LLM that may only *pick from a list* |
| **Convert** | hand-audited unit table per LOINC — deterministic or absent, never guessed |
| **Range** | the report's own interval when printed; an age- and sex-aware table when not |
| **Flag** | low / normal / high, plus critical limits and delta checks (below) |
| **Review** | anything uncertain queues for a human, and confirming teaches the system |

### The mapping cascade

Each stage is tried in order, and each **widens** the candidate pool rather
than narrowing to empty:

1. **Alias** — this user already confirmed what this printed name means. Free,
   deterministic, no network.
2. **Curated** — the ~100 printed names real reports use most (metabolic
   panel, CBC and differential, lipids, HbA1c, common allergy and infectious
   tests), each code looked up in the seeded LOINC table. Where one name is
   two tests the printed unit decides: "NEUTROPHILS 63.4 %" is a fraction of
   leukocytes, "3233 cells/uL" a count; with no unit it declines. Blood and
   serum only — "GLUCOSE" in a urine panel goes on down the cascade.
3. **Exact** — the printed name matches a LOINC component outright.
4. **Related, corroborated** — LOINC's associative `RELATEDNAMES2`, but only
   when a second signal agrees. A related name is *never* identity on its own.
5. **Narrowed fuzzy** — `rapidfuzz` over a pool narrowed by specimen and unit.
6. **LLM** — `gemini-3.5-flash`, offered a numbered list and required to return
   an index. It cannot invent a code, and it is expected to abstain.

Checked against every row of five real Quest and LabCorp sample reports (88
rows, each verified by hand against the PDF — `backend/tests/fixtures/real_world/`):
every value, unit and range extracted matches, and offline (no LLM) 81 rows
map to the right LOINC code with **none wrong** and 7 left for review. Before
that check, a positive SARS-CoV-2 result read as "NOT DETECTED", and
creatinine, five differential percentages, HbA1c and body weight mapped to
the wrong codes. See `PROVENANCE.md` there for the numbers.

Nothing auto-accepts below the confidence floor, and **critical analytes always
reach a human** when a probabilistic stage decided. Confidence is statistical;
those failures are categorical.

### What needs looking at

`/api/observations/{patient}/attention` answers the question that comes before
"how has this analyte moved": which results, anywhere in this patient's
history, crossed a published critical limit or fell outside their reference
interval. `/series` cannot answer it — you have to already know which analyte
to ask about, and a stack of reports is exactly where that knowledge goes
missing.

Each finding carries the value, the interval it was judged against, where that
interval came from, and the threshold it crossed. Nothing is a recommendation.

It also returns three counts, and those are the load-bearing part:

| | |
|---|---|
| `assessed_within_limits` | compared against a published limit, and inside it |
| `not_assessable` | no published limit for that analyte, or the unit does not match one |
| `awaiting_review` | mapping not yet confirmed, so judging it would be a guess |

`critical: []` on its own has the shape of an all-clear, and this system is not
entitled to give one. A result with no published limit has not been found safe;
it has not been checked. Returning the totals beside the findings is the same
three-states rule `flags.critical_for` already refuses to collapse, carried
through to the API.

### Beyond the reference interval

- **Critical values.** A potassium of 7.0 is not "high", it is a phone call.
  Limits are a hand-audited table keyed by LOINC **and unit**, and every flag
  carries the threshold it used and where that threshold came from.
- **Delta checks.** A result inside its interval that doubled since the last
  one is often the more important finding. Percent change against the patient's
  own previous charted point, inside a per-analyte time window.

Three states, never two: *no limit published for this analyte*, *checked and
within limits*, and *crossed*. An unassessed result must never read as
reassurance.

### Provenance

Every number traces back to the page it came from — the row exactly as printed,
the stage that mapped it, the confidence, the conversion factor, and where the
reference interval came from. A resolved value the user cannot trace is not
finished work.

### Leaving with your data

`/api/observations/{patient}/fhir` returns the whole record as a **FHIR R4**
bundle, and the Record screen downloads it. Every row goes out. A value
travels in the same unit as the range it was judged against; a row still
awaiting review is marked `preliminary` and carries the printed name only,
because a LOINC code in an export reads as a fact to whatever imports it.
The download is written to the access log.

`/privacy` in the app states what is stored, what is encrypted, and the one
thing that can leave the server (a test's printed name, unit and specimen,
never its value) in plain language.

---

## Who can see what

One account is not one body. A nurse with twelve patients and a parent tracking
a child are both ordinary, so the **subject** of the data is separate from the
**accessor** of it.

```
User ──Access(role, expires_at)──► Patient ──► Documents ──► Observations
                     │                            │      └─► the PDF, encrypted, in GridFS
                     │                            └─ DOB, sex, MRN (encrypted)
User ──► Aliases (per-user: how a lab prints things, not whose body it is)
User ──► Sessions (one per device; the access token names one)
Invite(email, role) ──► Patient        becomes an Access when accepted
AuditEntry ──► actor + patient + action
```

| Role | Read | Upload | Confirm mappings | Manage access |
|---|---|---|---|---|
| `owner` | ✓ | ✓ | ✓ | ✓ |
| `clinician` | ✓ | ✓ | ✓ | — |
| `nurse` | ✓ | ✓ | — | — |
| `viewer` | ✓ | — | — | — |

A nurse cannot confirm a mapping on purpose. Deciding what a number *is* is a
clinical judgement.

**Sharing.** Every grant is an invitation: a link mailed to the address, which
gives access only when someone signed in as that confirmed address accepts it.
The owner gets the same answer whether or not the address has an account, so
sharing cannot be used to find out who does. A grant can carry an expiry, for a
locum covering a shift. Ownership is handed over the same way, and the old
owner steps down to clinician only once the new one accepts.

---

## Security

| Concern | How |
|---|---|
| Access token | 15 min, in a **JS closure** — never localStorage, never a cookie |
| Session restore | httpOnly + SameSite refresh cookie, rotated on every use |
| Revocation | the token names a `Session`, resolved on **every request** |
| Stolen cookie | a replayed refresh token ends the session and is logged |
| Idle | 30 min server-side; the client clears the screen a minute earlier |
| Second factor | TOTP (RFC 6238), QR or typed key, each code accepted once, recovery codes, enforced after a grace period |
| Sign-up | the address is proven before an account exists; Google links only on request, never by address, and still asks for TOTP |
| Guessing | one Redis-backed limiter (per account when signed in, per proxy-verified address otherwise) *and* a per-account cooldown on wrong codes |
| Ownership | one gate, `access.require`: reach, second factor and audit entry together, declared by every patient route |
| Wrong owner | **404, not 403** — never confirm someone else's record exists |
| Parsing | each PDF in a child process with no secrets, capped in memory and time, tried once |
| At rest | PDF bytes, extracted text, DOB, sex, MRN, TOTP secret — AES-256-GCM |
| Logs | ids only. Never a filename: `oncology_panel.pdf` is a diagnosis |
| Caching | every response is `private, no-store` — PHI never reaches a disk cache or an intermediary proxy |
| Browser | a same-origin content policy with no inline code and no framing; fonts bundled, nothing third-party |
| Audit | every read and write of clinical data, recorded before anything is served; append-only and hash-chained, so an edit shows; a failed write refuses the request |

Two rules shape most of it. **Access and audit both live at one choke point**,
because thirty handlers means twenty-nine correct ones and one that forgot —
which is either an IDOR or a hole in the log. And **a refusal never confirms
existence**: an unreachable record answers exactly as a non-existent one does.

---

## Running it

```bash
npm run api      # FastAPI on :8000
```
```bash
npm run worker   # arq — extraction and mapping
```
```bash
npm run dev      # Vite on :5173, proxying /api to :8000
```

Both API and worker are needed for uploads to process. The API runs fine
without the worker — files are stored and can be replayed with **Re-read**.

**First run**

```bash
cd backend && python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env          # fill in MONGO_URI, JWT_SECRET, FIELD_ENCRYPTION_KEY
.venv/bin/python scripts/seed_loinc.py
cd ../frontend && npm install
```

`FIELD_ENCRYPTION_KEY` must be 32 bytes, base64:
`python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`

<a id="the-demo"></a>**The demo.** `/demo` needs no server and no setup on a
deployment. `scripts/export_demo.py` puts the six sample reports through the
pipeline (model stage off), asks the API everything the screens ask, and saves
the answers under `frontend/src/demo/data/`, and the reports and the record's
FHIR export under `frontend/public/demo-files/`. The browser answers the app's requests from those
files, and refuses anything that would change the record. Identifiers and the
run's own timestamps are normalised, so the export is byte-for-byte
repeatable: `tests/test_demo_export.py` rebuilds it on every CI run and fails
if the committed files differ. After a pipeline change, run
`python scripts/export_demo.py` and commit what it writes.

**Cold starts.** On a free instance the API sleeps when idle and takes about a
minute and a half to wake. The landing page, the demo and the privacy page
never call it. Pages that do ask `/api/health` until it answers and say it is
waking meanwhile, instead of letting the first request time out, and only a
browser that has signed in before asks to restore a session.

---

## Layout

```
backend/app/
  main.py          middleware: security headers, audit context
  deps.py          the only sanctioned way a handler gets a User
  access.py        the gate: reach, the second factor and the audit entry, together
  repo.py          reaching a record by a document or observation id, through the gate
  audit.py         append-only trail, written by the gate rather than by handlers
  blobs.py         stored PDFs in GridFS (a Mongo document stops at 16 MB)
  ratelimit.py     the one rate limiter, and whose request it is behind a proxy
  throttle.py      per-account cooldown on wrong codes
  security.py      passwords, tokens, field encryption, TOTP, recovery codes
  worker.py        arq jobs: extract -> map -> finalise; nightly disposal; stalled-job reaper
  pipeline/
    extract.py     PDF -> rows
    sandbox.py     runs extract.py in a child process capped in memory and time
    mapping.py     the mapping cascade
    units.py       hand-audited conversion table
    ranges.py      age- and sex-aware reference intervals
    flags.py       critical limits and delta checks
    insights.py    statements about a series
    llm.py         Gemini, index-only answers
    fhir.py        FHIR R4 export
  routers/         auth, patients, documents, observations, review, audit
frontend/src/
  api/client.js    token in a closure, single-flight refresh
  auth/            session state, idle lock
  demo/            the demo: the API answered in the browser from saved answers
  screens/         Trends, Reports, Upload, Review, Record, Security, Invite, Privacy, Demo
  sections/        the landing page: top bar, hero, three labs on one line, the cascade
  components/      Select, Modal, IntervalRail, Brand, Waiting (the cold-start notice)
  scale.js         value axes shared by every chart
  styles/tokens.css   the design system, light and dark
```

---

## Testing

```bash
cd backend && .venv/bin/python -m pytest -q
```

More than 500 backend tests, and the frontend's own under `npm test`. The
backend's run against a real MongoDB (`labledger_test`) rather than mocks,
because the things worth testing here are queries and indexes —
`test_extract.py`, `test_real_world.py` and `test_totp_vectors.py` are the
exceptions, calling pure functions directly with no database needed.

`test_demo_export.py` rebuilds the static demo from the pipeline and fails if
the committed copy differs, so the demo cannot drift from the code.

`test_choke_point.py` drives every route that names a patient and asserts the
three things the gate promises for each: a stranger gets 404, an overdue second
factor gets 403, and the owner's call leaves an audit entry. A route that skips
the gate fails the build.

The suite takes around twenty minutes against a remote Atlas cluster, and
**cannot be parallelised on a free tier** — each `pytest-xdist` worker needs
its own database, each needs its own copy of the 58k-row LOINC table, and four
of those exceeds 512 MB and blocks writes on the whole cluster. A local `mongod`
or a paid tier is the fix; a flag is not.

Against a local `mongod` the whole suite finishes in a few minutes, which is
what CI does — a `mongo:7` service container, seeded from the LOINC subset
committed under `backend/data/`, so it needs no network and no Atlas tier. CI
also lints with `ruff` and `oxlint`, builds the frontend, and brings the
compose demo up and signs in to it. Locally:

```bash
docker run -d -p 27017:27017 mongo:7
cd backend && python scripts/seed_loinc.py --drop
MONGO_URI=mongodb://127.0.0.1:27017 .venv/bin/python -m pytest -q
```

Seeding is not optional. Without it every printed name resolves to `unmapped`
and the mapping assertions stop meaning anything — the test fixture now refuses
to run against an empty LOINC table rather than letting that look like a pass.

The LLM is stubbed by an autouse fixture. Opt out with `@pytest.mark.live_llm`,
and expect a paid API call.

`test_totp_vectors.py` needs neither Mongo nor network — it checks the
hand-rolled TOTP implementation against RFC 6238's and RFC 4226's own
published test vectors, independent of `test_mfa.py`'s behavioural tests
(which generate a code and verify it with the same function, proving the two
agree with each other, not that either is correct against the standard).

---

## What this is not

Deployable in a hospital. The gap is not a to-do list, it is a different
category of work:

| | What it needs |
|---|---|
| **EHR integration** | HL7 v2 / FHIR against an interface engine. The FHIR export is a file a person downloads, not an interface. Nobody uploads PDFs on a ward. |
| **Clinical validation** | Measured sensitivity and specificity per analyte against a clinician-adjudicated gold set. |
| **Critical limits** | The shipped table is *illustrative adult values*. A deployment replaces it with limits its own laboratory director has signed. |
| **Regulatory** | The reviewable-basis boundary must be re-checked whenever interface copy changes. |
| **BAA and hosting** | A signed business associate agreement, and infrastructure inside its scope. |
| **Key management** | `FIELD_ENCRYPTION_KEY` lives in `.env`. Real deployment needs a KMS and rotation. |
| **Retention** | Documented retention periods and verified destruction, per jurisdiction. |
| **Breach procedure** | Detection, assessment and notification within statutory deadlines. |

The architecture is correct and defensible. It is not certified, and nothing in
the interface should ever suggest otherwise.

---

## Reading further

- [ARCHITECTURE.md](ARCHITECTURE.md) — how the pieces fit and why
