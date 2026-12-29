#!/usr/bin/env python3
"""Tests for coverage_api.py — all `urllib.request.urlopen` calls are mocked
so these tests stay deterministic and offline.

Per memory 0003, unit tests here are necessary but not sufficient: the
proposal's definition-of-done also requires a live audit run that successfully
reads a real chunk-2 CI artifact. These tests cover the reducer and the
failure-shape contract; they can't catch a URL-construction or zip-layout
bug on their own.

Runs under pytest, or standalone: `python3 test_coverage_api.py`.
"""

import email.message
import io
import json
import sys
import urllib.error
import zipfile
from unittest import mock

import coverage_api


# --------------------------------------------------------------------------- #
# Fake urlopen plumbing
# --------------------------------------------------------------------------- #
class _FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _make_zip(entry_name: str, payload: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(entry_name, payload)
    return buf.getvalue()


def _dispatcher(responses):
    """First-match-wins fake urlopen. `responses` is a list of
    `(url_substring, body_bytes)` pairs; an URL that matches none raises so
    unexpected request paths fail loudly instead of returning empty JSON."""
    def _fake(req, timeout=None):
        url = req.full_url
        for key, body in responses:
            if key in url:
                return _FakeResp(body)
        raise AssertionError(f"unexpected urlopen URL: {url}")
    return _fake


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #
def test_no_token_returns_not_measured():
    """Without GH_TOKEN the module stays import-safe and returns the same
    null-with-`_note` shape audit_testing used to emit before chunk 3."""
    out = coverage_api.gh_coverage("acme", "r", token=None)
    assert out["coverage_measured"] is False
    assert out["coverage_percent"] is None
    assert "GH_TOKEN" in out["_note"]
    assert "coverage_source_run_id" not in out


def test_happy_path_reads_percent_from_artifact_zip():
    """End-to-end: runs → artifacts → archive_download_url → zip → JSON →
    `totals.percent_covered` → `coverage_percent`."""
    coverage_json = json.dumps({"totals": {"percent_covered": 73.4}}).encode()
    zip_bytes = _make_zip("coverage.json", coverage_json)
    responses = [
        (
            "/actions/workflows/ci.yml/runs",
            json.dumps({"workflow_runs": [{"id": 4242}]}).encode(),
        ),
        (
            "/actions/runs/4242/artifacts",
            json.dumps({"artifacts": [{
                "name": "coverage-json",
                "archive_download_url": "https://example.invalid/download/42",
            }]}).encode(),
        ),
        ("example.invalid/download/42", zip_bytes),
    ]
    with mock.patch("urllib.request.urlopen", _dispatcher(responses)):
        out = coverage_api.gh_coverage("acme", "r", token="t")
    assert out["coverage_measured"] is True
    assert out["coverage_percent"] == 73.4
    assert out["coverage_source_run_id"] == 4242
    # Measured shape drops the `_note` placeholder.
    assert "_note" not in out


def test_no_artifact_returns_not_measured():
    """A successful main-branch run exists but didn't produce a coverage-json
    artifact (e.g. upload step was skipped or 3.13 cell was red)."""
    responses = [
        (
            "/actions/workflows/ci.yml/runs",
            json.dumps({"workflow_runs": [{"id": 4242}]}).encode(),
        ),
        (
            "/actions/runs/4242/artifacts",
            json.dumps({"artifacts": [{"name": "other-artifact"}]}).encode(),
        ),
    ]
    with mock.patch("urllib.request.urlopen", _dispatcher(responses)):
        out = coverage_api.gh_coverage("acme", "r", token="t")
    assert out["coverage_measured"] is False
    assert out["coverage_percent"] is None
    assert "no coverage-json" in out["_note"]
    # The run id surfaces in the note so an operator can click through.
    assert "4242" in out["_note"]


def test_bytes_fetch_drops_auth_on_cross_host_redirect():
    """GitHub's archive_download_url 302s to a signed Azure Blob URL; the
    Bearer token must NOT ride along across hosts or Azure rejects with 401.

    Simulates the live shape: the installed no-follow opener surfaces the
    302 as an HTTPError, and `_get_bytes` re-issues the request to the
    `Location` host without the Authorization header.
    """
    coverage_json = json.dumps({"totals": {"percent_covered": 55.5}}).encode()
    zip_bytes = _make_zip("coverage.json", coverage_json)

    archive_url = (
        "https://api.github.com/repos/acme/r/actions/artifacts/999/zip"
    )
    blob_url = "https://example.invalid/blob/999?sas=STAGING"

    def _dispatch(req, timeout=None):
        url = req.full_url
        auth = req.get_header("Authorization")

        if "/actions/workflows/ci.yml/runs" in url:
            return _FakeResp(
                json.dumps({"workflow_runs": [{"id": 999}]}).encode()
            )
        if "/actions/runs/999/artifacts" in url:
            return _FakeResp(json.dumps({"artifacts": [{
                "name": "coverage-json",
                "archive_download_url": archive_url,
            }]}).encode())
        if url == archive_url:
            # First call: Bearer token is required so GitHub resolves the
            # 302. The no-follow opener in production turns that 302 into
            # an HTTPError carrying the Location header.
            assert auth is not None, (
                "first request to archive_download_url must carry the "
                "Bearer token or GitHub won't issue the redirect"
            )
            hdrs = email.message.Message()
            hdrs["Location"] = blob_url
            raise urllib.error.HTTPError(
                url=url, code=302, msg="Found", hdrs=hdrs, fp=None,
            )
        if url == blob_url:
            # Second call: Azure's SAS token in the URL is the sole
            # credential. Any Authorization header here is the bug.
            assert auth is None, (
                f"Authorization header leaked across cross-host redirect "
                f"to {url!r}: {auth!r}"
            )
            return _FakeResp(zip_bytes)
        raise AssertionError(f"unexpected urlopen URL: {url}")

    with mock.patch("urllib.request.urlopen", _dispatch):
        out = coverage_api.gh_coverage("acme", "r", token="t")
    assert out["coverage_measured"] is True
    assert out["coverage_percent"] == 55.5
    assert out["coverage_source_run_id"] == 999


def test_404_on_artifacts_names_stage_and_status():
    """A 404 on the /runs/{id}/artifacts listing step surfaces that stage
    and the HTTP status in the `_note` (not just the exception class name),
    so the audit row distinguishes it from a 401 on the download step."""
    def _dispatch(req, timeout=None):
        url = req.full_url
        if "/actions/workflows/ci.yml/runs" in url:
            return _FakeResp(
                json.dumps({"workflow_runs": [{"id": 4242}]}).encode()
            )
        if "/actions/runs/4242/artifacts" in url:
            hdrs = email.message.Message()
            raise urllib.error.HTTPError(
                url=url, code=404, msg="Not Found", hdrs=hdrs, fp=None,
            )
        raise AssertionError(f"unexpected urlopen URL: {url}")

    with mock.patch("urllib.request.urlopen", _dispatch):
        out = coverage_api.gh_coverage("acme", "r", token="t")
    assert out["coverage_measured"] is False
    assert out["coverage_percent"] is None
    assert "/runs/{id}/artifacts" in out["_note"]
    assert "HTTP 404" in out["_note"]


def test_401_on_download_names_stage_and_status():
    """A 401 on the archive_download_url step (e.g. Azure rejects a leaked
    Bearer token) surfaces that stage and HTTP status in `_note`, so we
    can tell "auth leaked across redirect" apart from "token scope wrong
    on the runs listing"."""
    archive_url = (
        "https://api.github.com/repos/acme/r/actions/artifacts/999/zip"
    )

    def _dispatch(req, timeout=None):
        url = req.full_url
        if "/actions/workflows/ci.yml/runs" in url:
            return _FakeResp(
                json.dumps({"workflow_runs": [{"id": 999}]}).encode()
            )
        if "/actions/runs/999/artifacts" in url:
            return _FakeResp(json.dumps({"artifacts": [{
                "name": "coverage-json",
                "archive_download_url": archive_url,
            }]}).encode())
        if url == archive_url:
            hdrs = email.message.Message()
            raise urllib.error.HTTPError(
                url=url, code=401, msg="Unauthorized", hdrs=hdrs, fp=None,
            )
        raise AssertionError(f"unexpected urlopen URL: {url}")

    with mock.patch("urllib.request.urlopen", _dispatch):
        out = coverage_api.gh_coverage("acme", "r", token="t")
    assert out["coverage_measured"] is False
    assert out["coverage_percent"] is None
    assert "archive_download_url" in out["_note"]
    assert "HTTP 401" in out["_note"]


def test_zip_corrupt_returns_not_measured():
    """The archive_download_url returned something that isn't a valid zip —
    the function must degrade to not_measured with a zip-flagged `_note`."""
    responses = [
        (
            "/actions/workflows/ci.yml/runs",
            json.dumps({"workflow_runs": [{"id": 4242}]}).encode(),
        ),
        (
            "/actions/runs/4242/artifacts",
            json.dumps({"artifacts": [{
                "name": "coverage-json",
                "archive_download_url": "https://example.invalid/download/42",
            }]}).encode(),
        ),
        ("example.invalid/download/42", b"definitely not a zip"),
    ]
    with mock.patch("urllib.request.urlopen", _dispatcher(responses)):
        out = coverage_api.gh_coverage("acme", "r", token="t")
    assert out["coverage_measured"] is False
    assert out["coverage_percent"] is None
    assert "BadZipFile" in out["_note"]


# --------------------------------------------------------------------------- #
# Standalone runner
# --------------------------------------------------------------------------- #
def _run_standalone():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_standalone())
