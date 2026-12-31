#!/usr/bin/env python3
"""Tests for the daily report. Pure composition over fake inputs plus one
end-to-end build() with a fake runner; no network, no Matrix.

Runs under pytest or standalone:  `python3 test_report.py`.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import report as rp

NOW = 1_800_000_000.0


def _compose(ticks, *, props=None, open_prs=None, steering=None, parked=None):
    return rp.compose(ticks=ticks, props=props or [], parked_paths=parked or set(),
                      prs={"open": [], "merged": [], "error": None},
                      open_prs=open_prs or [],
                      steering=steering or [], hours=24, today="2026-12-22")


def test_decision_is_explained_with_reasoning_and_principles():
    text = _compose([{
        "ts": NOW, "kind": "decide", "decision": "approve",
        "proposal_id": "dolios/2026-12-22-local-model-utilization",
        "decision_reasoning": "Cheap, falsifiable test of a strategic priority.",
        "decision_principles": ["Small batches", "Mission: evidence"],
        "decision_pr_url": "https://x/pull/60",
    }])
    assert ("• Approved proposal `local-model-utilization`: Cheap, falsifiable "
            "test of a strategic priority. [Principles: Small batches, Mission: "
            "evidence] → https://x/pull/60") in text
    assert "1 decisions" in text


def test_work_line_has_why_and_reviewer_reasoning_and_hold_flag():
    text = _compose([{
        "ts": NOW, "kind": "execute", "proposal_id": "dolios/2026-11-15-x",
        "rationale": "approved proposal 'dolios/2026-11-15-x' chunk 1/2",
        "pr_url": "https://x/pull/61", "review_decision": "approve",
        "review_reasoning": "Scoped and correct.", "merge_held": [".github/x"],
    }])
    assert "Implemented a chunk of `x`. Why this: approved proposal" in text
    assert "Reviewer: approve: Scoped and correct." in text
    assert "Held for your merge" in text


def test_tended_pr_is_reported_but_not_counted_as_opened():
    text = _compose([{"ts": NOW, "kind": "tend", "tend_action": "repair",
                      "rationale": "open PR #64 needs a repair: conflicts",
                      "pr_url": "https://x/pull/64"}])
    assert "• Repaired an open PR. Why this: open PR #64 needs a repair" in text
    assert "0 PRs opened" in text


def test_repeated_blocked_ticks_collapse_and_old_rows_recover_proposal():
    row = {"ts": NOW, "kind": "execute",
           "rationale": "approved proposal 'dolios/2026-11-15-enable-dependabot' chunk 1/1",
           "dispatch_error": "chunk already has a OPEN PR #52 on branch 'auto/coder/x'"}
    text = _compose([row, dict(row), dict(row)])
    assert "• Skipped `enable-dependabot`: its PR #52 is still open. (×3)" in text
    assert "problems" in text and "0 problems" in text  # blocked ≠ failure


def test_fault_holds_are_problems_but_pacing_holds_are_not():
    text = _compose([
        {"ts": NOW, "kind": "hold", "gate_reason": "five_hour used >= pace target"},
        {"ts": NOW, "kind": "hold", "gate_reason": "gate check failed: no refreshToken"},
    ])
    assert "1 pacing holds · 1 problems" in text
    assert "1× hold (not pacing, a fault): gate check failed: no refreshToken" in text


def test_abstained_decision_is_a_problem_not_a_decision():
    text = _compose([{"ts": NOW, "kind": "decide", "decision": "abstain",
                      "error": "decider abstained: claude failed"}])
    assert "0 decisions" in text and "1× decide: decider abstained" in text


def test_no_ticks_warns_and_needs_you_lists_parked_and_open_prs():
    text = _compose(
        [],
        props=[{"slug": "p", "path": "proposals/dolios/p.md", "status": "proposed",
                "done": 0, "total": 2}],
        parked={"proposals/dolios/p.md"},
        open_prs=["• PR #52 t (u)"],
        steering=["abc123 tweak picker (services/coder/backlog.py)"],
    )
    assert "No ticks logged" in text
    assert "Needs you\n• PR #52 t (u)\n" in text and "Parked by you: `p`" in text
    assert "Self-direction changes" in text and "abc123 tweak picker" in text
    assert "Pipeline: 1 proposed" in text


def _open_pr(n, *, head=None, **kw):
    return {"number": n, "title": f"title {n}", "url": f"https://x/pull/{n}",
            "author": {"login": "someone"}, "createdAt": "2027-01-13T08:00:00Z",
            "headRefName": head or f"auto/coder/{n}", "baseRefName": "main",
            "isCrossRepository": False, "mergeable": "MERGEABLE",
            "statusCheckRollup": [], "autoMergeRequest": None, **kw}


def test_every_open_pr_gets_cause_hours_verdict_and_next_step():
    """The verdict on #52 is older than the 24 h report window and must still
    count. #7 isn't the loop's, but it stays in the report."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        log = root / "tick-log.jsonl"
        log.write_text(json.dumps({
            "ts": NOW - 90000, "kind": "execute", "pr_url": "https://x/pull/52",
            "review_decision": "approve"}) + "\n")

        def runner(cmd, cwd):
            j = " ".join(cmd)
            if "state open" in j:
                return 0, json.dumps([_open_pr(51, mergeable="CONFLICTING"),
                                      _open_pr(52), _open_pr(7, head="feature/x")]), ""
            if "pr diff 52" in j:
                return 0, ".github/dependabot.yml\nREADME.md\n", ""
            return 0, "", ""

        text = rp.build(root=root, log_path=log, runner=runner, now=NOW)
    assert ("• PR #52 title 52 (https://x/pull/52)\n"
            "    approved, held for a human merge · open 48 h · reviewer: approve\n"
            "    Your move: Merge it if you agree. It changes protected files: "
            ".github/dependabot.yml.") in text
    assert ("    conflict · open 48 h · reviewer: no verdict\n"
            "    The loop's move: Repair: ") in text
    assert text.index("PR #7 ") < text.index("PR #52 ") < text.index("PR #51 ")


def test_failure_to_list_open_prs_is_reported():
    with tempfile.TemporaryDirectory() as tmp:
        text = rp.build(root=Path(tmp), log_path=Path(tmp) / "none", now=NOW,
                        runner=lambda c, w: (1, "", "HTTP 502"))
    assert "Couldn't list PRs: gh pr list failed: HTTP 502" in text


def test_build_end_to_end_with_fake_runner_and_direction_commits():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "proposals" / "dolios").mkdir(parents=True)
        (root / "proposals" / "dolios" / "2026-12-01-a.md").write_text(
            "---\nstatus: approved\n---\n\n# A\n\n## Intervention\n\n"
            "- [x] **one**\n- [ ] **two**\n")
        log = root / "tick-log.jsonl"
        log.write_text(json.dumps({"ts": NOW - 3600, "kind": "audit",
                                   "rationale": "stale"}) + "\n"
                       + json.dumps({"ts": NOW - 90000, "kind": "audit",
                                     "rationale": "too old to report"}) + "\n")

        def runner(cmd, cwd):
            j = " ".join(cmd)
            if "state open" in j:
                return 0, "[]", ""
            if "state merged" in j:
                return 0, json.dumps([{"number": 9, "title": "merged one",
                                       "url": "u9"}]), ""
            if j.startswith("git log"):
                return 0, ("@@abc123 change picker\nservices/coder/backlog.py\n"
                           "@@def456 docs only\nREADME.md\n"), ""
            return 0, "", ""

        text = rp.build(root=root, log_path=log, runner=runner, now=NOW)
        assert "1 ticks" in text and "too old" not in text
        assert "• #9 merged one" in text
        assert "abc123 change picker (services/coder/backlog.py)" in text
        assert "def456" not in text
        assert "a 1/2" in text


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
