#!/usr/bin/env python3
"""Tests for pr_api.py. `urllib.request.urlopen` is mocked, so they run offline.

Runs under pytest, or standalone: `python3 test_pr_api.py`.
"""

import email.message
import json
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import audit
import pr_api

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
FIELDS = ("closed_30d", "stuck_30d", "stuck_hours_30d", "stuck_prs_30d")


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _pr(number, hours_open, *, closed_days_ago=1.0, updated_days_ago=None,
        ref="auto/coder/x", login="steve", head_repo="acme/r"):
    closed = NOW - timedelta(days=closed_days_ago)
    updated = closed if updated_days_ago is None else NOW - timedelta(days=updated_days_ago)
    return {
        "number": number,
        "user": {"login": login},
        "head": {"ref": ref, "repo": {"full_name": head_repo} if head_repo else None},
        "base": {"ref": "main", "repo": {"full_name": "acme/r"}},
        "created_at": _iso(closed - timedelta(hours=hours_open)),
        "closed_at": _iso(closed),
        "updated_at": _iso(updated),
    }


class _FakeResp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _measure(pages, *, urls=None):
    """Run gh_pr_metrics against `pages`; asking for any further page fails."""
    def fake(req, timeout=None):
        if urls is not None:
            urls.append(req.full_url)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
        return _FakeResp(json.dumps(pages[int(query["page"][0]) - 1]).encode())

    with mock.patch("urllib.request.urlopen", fake):
        return pr_api.gh_pr_metrics("acme", "r", token="t", now=NOW)


def _measure_error(exc):
    with mock.patch("urllib.request.urlopen", side_effect=exc):
        return pr_api.gh_pr_metrics("acme", "r", token="t", now=NOW)


def _assert_null(out, *in_note):
    assert all(out[f] is None for f in FIELDS), out
    for text in in_note:
        assert text in out["_note"], out["_note"]


def test_counts_stuck_loop_and_dependabot_prs():
    out = _measure([[
        _pr(9, 30.5),
        _pr(8, 2),
        _pr(7, 100, ref="dependabot/pip/ruff-1", login="dependabot[bot]"),
    ]])
    assert out == {
        "closed_30d": 3, "stuck_30d": 2, "stuck_hours_30d": 130.5, "stuck_prs_30d": [7, 9],
    }


def test_exactly_24_hours_is_not_stuck():
    assert _measure([[_pr(1, 24)]])["stuck_30d"] == 0


def test_ignores_human_prs_and_lookalike_branches():
    out = _measure([[
        _pr(1, 50, ref="fix/thing"),
        _pr(2, 50, head_repo="mallory/r"),           # fork using our prefix
        _pr(3, 50, head_repo=None),                  # deleted fork
        _pr(4, 50, ref="dependabot/pip/ruff-1"),     # not written by Dependabot
    ]])
    assert out["closed_30d"] == 0
    assert out["stuck_prs_30d"] == []


def test_window_is_by_close_time_not_update_time():
    # A late comment on an old PR moves `updated_at` but not `closed_at`.
    out = _measure([[_pr(1, 50, closed_days_ago=31, updated_days_ago=1),
                     _pr(2, 50, closed_days_ago=29)]])
    assert out["stuck_prs_30d"] == [2]


def test_no_closed_prs_is_a_measured_zero():
    out = _measure([[]])
    assert out == {
        "closed_30d": 0, "stuck_30d": 0, "stuck_hours_30d": 0, "stuck_prs_30d": [],
    }


def test_reads_further_pages_until_the_window_is_covered():
    urls = []
    pages = [
        [_pr(n, 1) for n in range(300, 200, -1)],
        # Last entry was updated before the window, so page 3 is never fetched.
        # PR 201 repeats, as when a PR is updated between the two requests.
        [_pr(201, 1)] + [_pr(n, 48) for n in range(200, 102, -1)]
        + [_pr(102, 48, closed_days_ago=40)],
    ]
    out = _measure(pages, urls=urls)
    assert out["closed_30d"] == 198
    assert out["stuck_30d"] == 98
    assert len(urls) == 2
    query = urllib.parse.parse_qs(urllib.parse.urlparse(urls[0]).query)
    assert query["state"] == ["closed"]
    assert query["sort"] == ["updated"]
    assert query["direction"] == ["desc"]


def test_page_limit_reports_nulls_not_a_partial_count():
    page = [_pr(n, 48) for n in range(100)]
    _assert_null(_measure([page] * pr_api._MAX_PAGES), f"{pr_api._MAX_PAGES} pages")


def test_no_token_reports_nulls_without_calling_the_api():
    with mock.patch("urllib.request.urlopen", side_effect=AssertionError("called")):
        out = pr_api.gh_pr_metrics("acme", "r", token=None)
    _assert_null(out, "GH_TOKEN")


def test_http_error_note_names_status_and_stage():
    exc = urllib.error.HTTPError("u", 403, "Forbidden", email.message.Message(), None)
    _assert_null(_measure_error(exc), "HTTP 403", "/pulls")


def test_network_and_parse_errors_report_nulls():
    _assert_null(_measure_error(urllib.error.URLError("down")), "network error")
    _assert_null(_measure_error(TimeoutError()), "network error")
    _assert_null(_measure([{"message": "not a list"}]), "parse error")


def _audit_prs(origin, token):
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", tmp], check=True)
        if origin:
            subprocess.run(["git", "remote", "add", "origin", origin], cwd=tmp, check=True)
        return audit.audit_prs(Path(tmp), gh_token=token)


def test_audit_prs_queries_the_origin_repo():
    urls = []

    def fake(req, timeout=None):
        urls.append(req.full_url)
        return _FakeResp(b"[]")

    with mock.patch("urllib.request.urlopen", fake):
        out = _audit_prs("git@github.com:acme/r.git", "t")
    assert out["closed_30d"] == 0
    assert "/repos/acme/r/pulls?" in urls[0]


def test_audit_prs_notes_missing_token_and_unknown_repo_separately():
    with mock.patch("urllib.request.urlopen", side_effect=AssertionError("called")):
        _assert_null(_audit_prs("git@github.com:acme/r.git", None), "GH_TOKEN")
        _assert_null(_audit_prs(None, "t"), "--gh-repo")


def test_stuck_prs_raise_no_gap_yet():
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", tmp], check=True)
        snap = audit.run(Path(tmp), "t")
    assert snap["metrics"]["prs"]["closed_30d"] is None
    stuck = _measure([[_pr(1, 500)]])
    assert stuck["stuck_30d"] == 1
    assert audit.derive_gaps({**snap["metrics"], "prs": stuck}) == snap["gaps"]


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
