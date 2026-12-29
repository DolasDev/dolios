---
name: auditor-notes-should-name-http-status-and-stage
description: When a GH-API-backed auditor metric falls back to not-measured, the _note should carry the HTTP status code AND which of the sub-calls failed — a bare exception class name (e.g. "HTTPError") erases the information a reader needs to tell apart "403 token scope", "404 artifact gone", "401 cross-host-redirect leak"
metadata:
  type: feedback
---

# Auditor `_note` fallbacks must name the HTTP status + the failing stage

## The rule

Any auditor module that walks multiple GH API calls to compute a metric
(e.g. `ci_api.py`, `coverage_api.py`, and whatever future modules land
for OSV-Scanner / Scorecard / Dependabot alerts) must, on failure,
emit a `_note` that names **which** call failed and **what the HTTP
status code was**. A `_note` of the form
`"coverage artifact fetch failed (HTTPError)"` is too lossy: the
remeasure's reader can't tell whether this is falsification case 1
(CI didn't run), case 2 (artifact retention expired), or case 4
(token scope insufficient) — each needs a different follow-up.

Target shape:

```
"coverage artifact fetch failed at archive_download_url (HTTP 401)"
"coverage artifact fetch failed at /runs?branch=main (HTTP 403)"
"coverage artifact fetch failed at /runs/{id}/artifacts (HTTP 404)"
```

## Why

Remeasure of
`proposals/dolios/2026-11-15-adopt-coverage-measurement.md` on
2026-12-29. POST row showed `testing.coverage_measured: false` and
`_note: "coverage artifact fetch failed (HTTPError)"`. The three
falsification cases in the Measurement plan each predicted a
different symptom:

| Case                          | Expected status | Expected stage         |
|-------------------------------|-----------------|------------------------|
| 2. Artifact retention expired | 404             | `/runs/{id}/artifacts` |
| 4. Token scope insufficient   | 403             | `/runs?branch=main`    |
| (unanticipated — see below)   | 401             | `archive_download_url` |

But the `_note` only said "HTTPError", which is Python's
`urllib.error.HTTPError` — a superclass that covers 400–599 across
every step. I had to open the module, patch `urlopen` to print the
exception, and re-run against the live GH API to find out it was a
**401** on the **archive download**, not a 403 on the runs listing.
That diagnosis step is cheap to do once but the proposal author or
reviewer shouldn't need to run live code against GitHub to read a
remeasure row.

The actual root cause the 401 pointed at is its own worth-remembering
bug (next section), but the point of *this* memory is that the
remeasure Outcome could not be written correctly until the specific
HTTP status was recovered by hand. Future remeasures of
`coverage_api`, `ci_api`, or anything cut from the same template will
land the same ambiguity.

### Bonus lesson from the same incident

`urllib.request.urlopen` follows 302 redirects by default and
**carries the `Authorization: Bearer <GH_TOKEN>` header across to
the redirected host**. GitHub's `archive_download_url` for a workflow
artifact redirects to an Azure Blob Storage URL that already embeds
its own SAS token; adding a stray `Authorization` header causes Azure
to 401. The fix is any of:

1. Do the 302 by hand: `urlopen(request).geturl()` to read the
   `Location`, then issue a second, auth-less `urlopen` on the
   location. Simplest; one extra call.
2. Install a custom `HTTPRedirectHandler` that strips
   `Authorization` on host change and use it via an opener.
3. Switch the fetch to `requests` or `httpx`, both of which strip
   auth on cross-host redirect by default.

This specific bug (urllib + GH artifact fetch + Azure blob) is a
one-liner to work around, but it's a **class** pattern: any
future auditor module that hits a GH endpoint which 302s to a
signed foreign-host URL (Pages, LFS, release asset downloads)
will have the same shape.

## How to apply

- **When writing an auditor module** that hits ≥2 GH API calls,
  wrap each `_get_json` / `_get_bytes` in a try/except that catches
  `urllib.error.HTTPError` specifically, reads `exc.code`, and
  surfaces both `exc.code` and a short stage name in the `_note`.
  Keep the catch-all `URLError`/`OSError`/`ValueError` branch as a
  fallback but name it as "network error" / "parse error", not just
  the exception class.
- **When writing a proposal** that depends on a not-yet-shipped
  GH-API-backed metric, require in the Measurement plan that the
  auditor's fallback `_note` carries the HTTP status code and
  stage — not just the exception class. The falsification cases
  should name the specific `_note` strings they expect to see, so
  a reader can tell at a glance which one happened.
- **When reading a remeasure Outcome** whose primary metric missed
  with a generic `_note`: before concluding "the work didn't
  land", run the reader module manually (`python3 -c "from
  services.auditor.X import f; print(f(...))"`) to get the
  specific error. The cost is small; the information gain is big.
- **When debugging a `urllib.request.urlopen` call against a GH
  endpoint that 302s to a signed URL**, the first thing to check
  is whether the `Authorization` header is leaking across the
  redirect. If the eventual blob host 401s with an
  Azure-blob-style message, that's it.

## When NOT to apply this

- **Single-call auditors** (e.g. `audit_docs`'s filesystem
  stat()s) don't need stage info — there's only one stage.
- **Proof-of-concept auditor code** — not every one-off probe
  needs this. The rule applies to modules that ship into
  `audit.py`'s `metrics` dict and get consumed by remeasure
  Outcomes.

## Apply to

- **The fix proposal that closes the coverage-measurement gap**
  (the follow-up to
  `proposals/dolios/2026-11-15-adopt-coverage-measurement.md`
  — likely `fix-coverage-api-auth-redirect` or similar). Two
  changes:
  1. Fix the auth-leak-on-redirect bug (see Bonus lesson).
  2. Tighten `coverage_api.py`'s error handling to carry the
     HTTP status and stage name.
  Both chunks should be strictly additive; the module still
  returns the same `_not_measured` shape on any residual failure.
- **`services/auditor/ci_api.py`**, which has the same shape and
  the same `_fetch_runs` → `_compute` sequence. It's not currently
  broken (doesn't need the artifact download step), but the
  `_note` emission on a future 403/404 would be equally lossy.
- **Future auditor modules** for OSV-Scanner alerts
  (`/repos/.../dependabot/alerts`), Scorecard results (API or
  artifact), or anything that walks `/repos/.../actions/...`
  endpoints. The template to copy is `ci_api.py` + the fix above,
  not `coverage_api.py` as currently written.

Related:

- [[0003-gh-actions-api-branch-filter-hides-pr-runs]] — the direct
  ancestor. That memory said "measurement is the test; unit tests
  of the reducer aren't enough". This memory extends it:
  measurement is the test, *and* the test's output needs to be
  readable without rerunning the code. If the remeasure row
  doesn't tell you which case failed, the dogfood clause only
  half-worked.
- [[0006-presence-metrics-hide-broken-content]] — the sibling
  critique on the audit side: the V0 presence probes only ask
  "does the file exist?", not "does it work?". Here we have the
  opposite failure mode: the probe *does* run the live integration,
  but when it fails it discards the diagnostic info.
- [[0011-ci-median-runtime-is-over-runs-not-files]] — different
  class of auditor-reasoning error (misunderstanding the metric's
  shape), but same larger theme that reviewing the auditor's
  outputs needs the same rigour as reviewing code.
