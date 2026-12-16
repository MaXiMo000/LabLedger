# Security

## Reporting a vulnerability

Please open a private security advisory on this repository rather than a
public issue. If you would rather email, use the address on the GitHub profile
of the maintainer and say "LabLedger" in the subject.

Expect an acknowledgement within a week. Please give a reasonable window to
ship a fix before disclosing publicly.

## What this system holds

LabLedger stores laboratory reports: PDF bytes, extracted text, dates of
birth, sex, medical record numbers, and results. Treat any finding that
touches those as high severity by default.

The controls the design depends on, all covered by the test suite:

| Concern | How |
|---|---|
| Access token | short-lived, held in a JS closure — never localStorage, never a cookie |
| Session restore | httpOnly + SameSite refresh cookie, rotated on every use |
| Revocation | the token names a `Session`, resolved on every request |
| Replayed refresh token | ends the session and is logged |
| Idle | sessions end server-side after a short idle period |
| Second factor | TOTP (RFC 6238), each code accepted once, recovery codes, enforced after a grace period |
| Sign-up | the address is proven before an account exists; Google links only on request, never by address, and still asks for TOTP |
| Ownership | one gate, `access.require`: reach, second factor and audit entry together, declared by every patient route |
| Wrong owner | **404, not 403** — a refusal never confirms a record exists |
| Sharing | every grant is an invitation the recipient accepts; the answer never says whether an address has an account |
| Guessing | rate limits counted in Redis, per account or per proxy-verified client address, plus a per-account cooldown on wrong codes |
| Uploads | size capped while the body arrives; PDF magic bytes checked; files stored encrypted in GridFS |
| Parsing | each PDF in a child process with no secrets, capped in memory and time, tried once |
| At rest | PDF bytes, extracted text, DOB, sex, MRN and TOTP secret are AES-256-GCM |
| Logs | ids only, never filenames — `oncology_panel.pdf` is itself a diagnosis |
| Caching | every response carries `Cache-Control: private, no-store` |
| Browser | a same-origin content policy with no inline code and no framing; fonts bundled, nothing third-party |
| Audit | every read and write of clinical data, recorded before anything is served; append-only and hash-chained, so an edit shows; a failed write refuses the request |

Two rules shape most of it. **Access and audit live at one choke point**,
because thirty handlers means twenty-nine correct ones and one that forgot —
which is either an IDOR or a hole in the log. And **a refusal never confirms
existence**.

## Clinical safety

This is not a medical device and must not be used to make clinical decisions.
Reports of *incorrect results* — a bad unit conversion, a wrong reference
interval, a missed critical value — are treated as security-grade issues, not
ordinary bugs, because being confidently wrong is the failure mode that
matters here.

## Scope

Out of scope: findings that require a compromised host or browser, rate-limit
observations without a demonstrated impact, and automated scanner output with
no working proof of exploitability.
