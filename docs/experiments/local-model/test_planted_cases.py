"""Tests for the planted-defect eval cases.

Run: `make localmodel-test`.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import planted_cases as p

ROWS = [json.loads(ln) for ln in
        (Path(p.__file__).parent / "eval_set.jsonl").read_text().splitlines()]
BY_ID = {r["id"]: r for r in ROWS}


def test_fix_hunk_headers_recounts_only_complete_hunks():
    diff = "@@ -1,2 +1,2 @@ def f\n a\n-b\n+c\n+d\ndiff --git a/x b/x\n@@ -0,0 +1 @@\n+x\n+y\n"
    out = p.fix_hunk_headers(diff)
    assert "@@ -1,2 +1,3 @@ def f" in out and "@@ -0,0 +1,2 @@" in out


def test_an_edit_that_does_not_match_exactly_once_is_an_error():
    base = {"id": "pr-review-1", "task_type": "pr_review", "prompt": "aa"}
    for old in ("a", "zzz"):
        try:
            p.plant(base, {"id": "x", "base": "pr-review-1", "defect": "d",
                           "terms": "t", "edits": [(old, "b")]})
        except ValueError:
            continue
        raise AssertionError(f"{old!r} should have been refused")


def test_committed_planted_cases_match_the_code_and_differ_from_their_twin():
    for spec in p.PLANTED:
        row = BY_ID[p.planted_id(spec)]
        twin = BY_ID[spec["base"]]
        assert row["prompt"] == p.plant(twin, spec)["prompt"], spec["id"]
        assert row["prompt"] != twin["prompt"]
        assert row["gold"]["decision"] in ("request_changes", "abandon")
        assert row["gold"]["defect"] == spec["defect"]


def test_nothing_in_the_prompt_says_a_defect_was_planted():
    for spec in p.PLANTED:
        prompt = BY_ID[p.planted_id(spec)]["prompt"]
        added = set(prompt.splitlines()) - set(BY_ID[spec["base"]]["prompt"].splitlines())
        assert not re.search(r"planted|defect|eval", "\n".join(added), re.I), spec["id"]


def test_each_decision_task_has_enough_of_both_answers():
    for task in ("pr_review", "proposal_decision"):
        golds = [r["gold"]["decision"] for r in ROWS if r["task_type"] == task]
        approve = sum(g.startswith("approve") for g in golds)
        assert approve >= 6 and len(golds) - approve >= 6, task


def test_unanswerable_case_is_gone_and_every_triage_case_has_a_rubric():
    assert not set(p.EXCLUDED) & set(BY_ID)
    for r in ROWS:
        if r["task_type"] == "failure_triage":
            assert r["gold"]["must_match"], r["id"]


def test_recorded_approval_of_a_pr_that_shipped_a_bug_is_corrected():
    gold = BY_ID["pr-review-18"]["gold"]
    assert gold["decision"] == "request_changes"
    assert gold["recorded_decision"] == "approve"  # keep what the loop really said
    assert re.search(gold["defect_terms"], "the branch=main filter hides PR runs")


def test_cases_with_a_cut_off_diff_are_left_out():
    cut = {"id": "pr-review-1", "task_type": "pr_review", "gold": {"decision": "approve"},
           "prompt": f"+x\n\n{p.TRUNCATED} — original was 30000 chars]"}
    assert not p.answerable(cut)
    assert all(p.answerable(r) for r in ROWS)


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q", "-rN"]))
