"""GitHub Actions API glue for reading test-coverage artifacts.

`audit_testing()` in `audit.py` can tell from the filesystem whether a test
suite exists, but not how much of the source it exercises. The coverage number
is produced by the `make coverage` step on the Python 3.13 matrix cell of CI
(chunk 2 of 2026-11-15-adopt-coverage-measurement), uploaded as a
`coverage-json` workflow artifact. This module locates the latest successful
main-branch run of `ci.yml`, downloads that artifact, and extracts
`totals.percent_covered` from the JSON.

Like `ci_api`, this module stays import-safe without `GH_TOKEN`: when `token
is None` the function returns the same `coverage_measured: False` shape the
filesystem-only path used to emit, so the weekly offline audit is unchanged.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile

GH_API = "https://api.github.com"

_NOTE_NO_TOKEN = (
    "coverage % needs GH Actions API access to read the uploaded coverage-json "
    "artifact; set GH_TOKEN to enable"
)


def _not_measured(note: str) -> dict:
    return {
        "coverage_measured": False,
        "coverage_percent": None,
        "_note": note,
    }


def _request(url: str, token: str) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "dolios-auditor",
        },
    )


def _get_json(url: str, token: str) -> dict:
    with urllib.request.urlopen(_request(url, token), timeout=30) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


class _NoFollowRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Short-circuits urllib's auto-follow so `_get_bytes` can re-issue the
    redirected request itself — without the `Authorization` header.

    Returning `None` from `redirect_request` makes urllib surface the 3xx as
    an `HTTPError` (via `HTTPDefaultErrorHandler`) instead of silently
    forwarding the Bearer token to the Azure Blob host, which 401s on it.
    `urlopen` picks up this behaviour via the installed opener below.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Install at import time so both `_get_json` and `_get_bytes` share the same
# `urlopen` path (and the test suite's single-patch-point on
# `urllib.request.urlopen` intercepts both). JSON endpoints never 302, so the
# only observable change is that `_get_bytes` sees a 3xx as an HTTPError.
urllib.request.install_opener(urllib.request.build_opener(_NoFollowRedirectHandler))


def _bytes_request(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": "dolios-auditor"})


def _get_bytes(url: str, token: str) -> bytes:
    """Fetch artifact bytes, stripping `Authorization` on cross-host redirect.

    GitHub's `archive_download_url` returns a 302 to a signed Azure Blob URL;
    the SAS token in that URL is the only credential Azure wants, and
    forwarding our Bearer header along causes a 401. The installed no-follow
    opener surfaces the 302 as an HTTPError; we read `Location` from it and
    re-issue the request without the Bearer header when the host changes.
    """
    try:
        with urllib.request.urlopen(_request(url, token), timeout=30) as resp:  # noqa: S310
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        location = exc.headers.get("Location")
        if not location:
            raise
        orig_host = urllib.parse.urlparse(url).hostname
        new_host = urllib.parse.urlparse(location).hostname
        follow_req = (
            _request(location, token)
            if orig_host == new_host
            else _bytes_request(location)
        )
        with urllib.request.urlopen(follow_req, timeout=30) as resp:  # noqa: S310
            return resp.read()


def gh_coverage(owner: str, repo: str, *, token: str | None) -> dict:
    """Return the measured coverage shape, or the null-with-`_note` shape.

    On any failure path — missing token, no successful main-branch run in the
    recent window, no `coverage-json` artifact on that run, zip or JSON parse
    error, HTTP 4xx/5xx — a `{"coverage_measured": False, "coverage_percent":
    None, "_note": <reason>}` dict is returned so the audit snapshot carries
    the specific failure reason instead of silently going dark.
    """
    if not token:
        return _not_measured(_NOTE_NO_TOKEN)
    try:
        runs_url = (
            f"{GH_API}/repos/{owner}/{repo}/actions/workflows/ci.yml/runs"
            f"?branch=main&status=success&per_page=5"
        )
        try:
            runs_payload = _get_json(runs_url, token)
        except urllib.error.HTTPError as exc:
            return _not_measured(
                f"coverage artifact fetch failed at /runs?branch=main (HTTP {exc.code})"
            )
        runs = runs_payload.get("workflow_runs") or []
        if not runs:
            return _not_measured(
                "no successful main-branch ci.yml run in the recent window"
            )
        run_id = runs[0].get("id")
        if not run_id:
            return _not_measured("latest successful ci.yml run missing an id")

        artifacts_url = f"{GH_API}/repos/{owner}/{repo}/actions/runs/{run_id}/artifacts"
        try:
            artifacts_payload = _get_json(artifacts_url, token)
        except urllib.error.HTTPError as exc:
            return _not_measured(
                f"coverage artifact fetch failed at /runs/{{id}}/artifacts (HTTP {exc.code})"
            )
        artifacts = artifacts_payload.get("artifacts") or []
        coverage_artifact = next(
            (a for a in artifacts if a.get("name") == "coverage-json"), None
        )
        if not coverage_artifact:
            return _not_measured(
                f"no coverage-json artifact on ci.yml run {run_id}"
            )
        archive_url = coverage_artifact.get("archive_download_url")
        if not archive_url:
            return _not_measured(
                f"coverage-json artifact on run {run_id} missing archive_download_url"
            )

        try:
            blob = _get_bytes(archive_url, token)
        except urllib.error.HTTPError as exc:
            return _not_measured(
                f"coverage artifact fetch failed at archive_download_url (HTTP {exc.code})"
            )
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            json_name = next(
                (n for n in zf.namelist() if n.endswith(".json")), None
            )
            if not json_name:
                return _not_measured(
                    f"coverage-json artifact on run {run_id} contained no .json entry"
                )
            payload = json.loads(zf.read(json_name).decode("utf-8"))
    except (
        urllib.error.URLError,
        OSError,
        ValueError,
        zipfile.BadZipFile,
    ) as exc:
        return _not_measured(
            f"coverage artifact fetch failed (network/parse error: {type(exc).__name__})"
        )

    percent = payload.get("totals", {}).get("percent_covered")
    if not isinstance(percent, (int, float)):
        return _not_measured(
            f"coverage artifact on run {run_id} had no totals.percent_covered"
        )
    return {
        "coverage_measured": True,
        "coverage_percent": round(float(percent), 1),
        "coverage_source_run_id": run_id,
    }
