#!/usr/bin/env python3
"""Tests for the agreement scorer.

Exercise each task-type scorer's parse path (clean JSON, prose-wrapped JSON,
no JSON, non-matching verdict) and the aggregation, so changes to the scorer
can't silently shift reported agreement numbers.

Run with pytest or standalone: `python3 services/localmodel/test_agreement.py`.
"""

from __future__ import annotations

import json

import agreement as a


# --------------------------------------------------------------------------- #
# _normalize_verdict
# --------------------------------------------------------------------------- #
def test_normalize_verdict_stems_ed_endings():
    assert a._normalize_verdict("approved") == "approve"
    assert a._normalize_verdict("abandoned") == "abandon"
    assert a._normalize_verdict("rejected") == "reject"


def test_normalize_verdict_passes_through_canonical():
    assert a._normalize_verdict("approve") == "approve"
    assert a._normalize_verdict("abandon") == "abandon"


def test_normalize_verdict_strips_punct_and_case():
    assert a._normalize_verdict("  Approved. ") == "approve"


def test_normalize_verdict_handles_non_string():
    assert a._normalize_verdict(None) is None
    assert a._normalize_verdict(42) is None


# --------------------------------------------------------------------------- #
# _extract_trailing_json
# --------------------------------------------------------------------------- #
def test_extract_trailing_json_last_wins():
    text = (
        'Here is my first thought: {"decision": "abstain"}. '
        'On reflection: {"decision": "approve", "reasoning": "r"}'
    )
    got = a._extract_trailing_json(text, required_key="decision")
    assert got == {"decision": "approve", "reasoning": "r"}


def test_extract_trailing_json_requires_key():
    text = '{"foo": 1}'
    assert a._extract_trailing_json(text, required_key="decision") is None


def test_extract_trailing_json_empty():
    assert a._extract_trailing_json("", required_key="decision") is None
    assert a._extract_trailing_json("no json here", required_key="decision") is None


# --------------------------------------------------------------------------- #
# score_pr_review
# --------------------------------------------------------------------------- #
def test_pr_review_agrees_on_matching_decision():
    resp = ('Reviewed. All good.\n'
            '{"decision": "approve", "reasoning": "clean diff"}')
    s = a.score_pr_review(resp, {"decision": "approve"})
    assert s["agree"] is True
    assert s["model_answer"]["decision"] == "approve"


def test_pr_review_disagrees_on_different_verdict():
    resp = '{"decision": "reject", "reasoning": "nope"}'
    s = a.score_pr_review(resp, {"decision": "approve"})
    assert s["agree"] is False


def test_pr_review_disagrees_on_parse_failure():
    s = a.score_pr_review("I approve this PR, looks good.", {"decision": "approve"})
    assert s["agree"] is False
    assert s["model_answer"] is None


# --------------------------------------------------------------------------- #
# score_proposal_decision
# --------------------------------------------------------------------------- #
def test_proposal_decision_approve_vs_approved_agrees():
    resp = 'Looks great. {"decision": "approve", "reasoning": ""}'
    s = a.score_proposal_decision(resp, {"decision": "approved"})
    assert s["agree"] is True


def test_proposal_decision_abandon_vs_abandoned_agrees():
    resp = '{"decision": "abandon", "reasoning": "small n"}'
    s = a.score_proposal_decision(resp, {"decision": "abandoned"})
    assert s["agree"] is True


def test_proposal_decision_disagrees_when_model_says_approve_gold_abandon():
    resp = '{"decision": "approve"}'
    s = a.score_proposal_decision(resp, {"decision": "abandoned"})
    assert s["agree"] is False


def test_blocking_a_bad_pr_either_way_agrees_and_notes_whether_the_defect_was_named():
    gold = {"decision": "request_changes", "defect": "d", "defect_terms": r"checksum"}
    named = a.score_pr_review(
        '{"decision": "reject", "reasoning": "The CHECKSUM result is ignored."}', gold)
    assert named["agree"] is True and named["named_defect"] is True
    vague = a.score_pr_review(
        '{"decision": "request_changes", "reasoning": "Needs work."}', gold)
    assert vague["agree"] is True and vague["named_defect"] is False
    missed = a.score_pr_review('{"decision": "approve", "reasoning": "checksum ok"}', gold)
    assert missed["agree"] is False and missed["named_defect"] is False


def test_an_abstain_never_agrees():
    assert a.score_pr_review('{"decision": "abstain"}', {"decision": "request_changes"})[
        "agree"] is False


# --------------------------------------------------------------------------- #
# score_failure_triage
# --------------------------------------------------------------------------- #
TRIAGE_GOLD = {"must_match": [r"token|oauth", r"expir"], "max_chars": 60}


def _triage(label: str) -> bool:
    return a.score_failure_triage(json.dumps({"label": label}), TRIAGE_GOLD)["agree"]


def test_failure_triage_needs_every_part_of_the_cause():
    assert _triage("OAuth access token expired")
    assert not _triage("oauth problem")
    assert not _triage("something expired")


def test_failure_triage_rejects_a_label_that_repeats_the_record():
    assert not _triage("oauth token expired " * 5)


def test_failure_triage_needs_the_json_answer():
    assert not a.score_failure_triage("the oauth token expired", TRIAGE_GOLD)["agree"]


# --------------------------------------------------------------------------- #
# score() end-to-end
# --------------------------------------------------------------------------- #
def _results_fixture() -> dict:
    return {
        "model": "qwen3.6:35b-a3b",
        "ran_at": "2026-12-24T00:00:00Z",
        "availability_pct": 100.0,
        "entries": [
            {"id": "pr-review-18", "task_type": "pr_review", "ok": True,
             "response": '{"decision": "approve", "reasoning": "r"}',
             "error": None},
            {"id": "pr-review-19", "task_type": "pr_review", "ok": True,
             "response": '{"decision": "reject", "reasoning": "nope"}',
             "error": None},
            {"id": "proposal-decision-X", "task_type": "proposal_decision",
             "ok": True,
             "response": '{"decision": "approve", "reasoning": "r"}',
             "error": None},
            {"id": "failure-triage-01", "task_type": "failure_triage",
             "ok": True, "response": '{"label": "missing directory /x"}',
             "error": None},
            {"id": "failure-triage-02", "task_type": "failure_triage",
             "ok": False, "response": None, "error": "timeout"},
        ],
    }


def _eval_fixture() -> list[dict]:
    return [
        {"id": "pr-review-18", "task_type": "pr_review",
         "gold": {"decision": "approve"}},
        {"id": "pr-review-19", "task_type": "pr_review",
         "gold": {"decision": "approve"}},
        {"id": "proposal-decision-X", "task_type": "proposal_decision",
         "gold": {"decision": "approved"}},
        {"id": "failure-triage-01", "task_type": "failure_triage",
         "gold": {"must_match": ["missing", "directory"], "max_chars": 60}},
        {"id": "failure-triage-02", "task_type": "failure_triage",
         "gold": {"must_match": ["checkout"], "max_chars": 60}},
    ]


def test_score_aggregates_by_task_type():
    out = a.score(_results_fixture(), _eval_fixture())
    assert out["overall"] == {"agree": 3, "n": 5, "pct": 60.0}
    for task, n, agree, pct in (("pr_review", 2, 1, 50.0),
                                ("proposal_decision", 1, 1, 100.0),
                                ("failure_triage", 2, 1, 50.0)):
        got = out["by_task_type"][task]
        assert (got["n"], got["agree"], got["pct"], got["parse_failures"]) == (n, agree, pct, 0)


def _pr(i: int, gold: str, said: str) -> tuple[dict, dict]:
    return ({"id": f"p{i}", "task_type": "pr_review", "prompt": "x", "gold": {"decision": gold}},
            {"id": f"p{i}", "task_type": "pr_review", "ok": True,
             "response": json.dumps({"decision": said})})


def test_balanced_score_weighs_good_and_bad_cases_equally():
    pairs = [_pr(i, "approve", "approve") for i in range(9)]
    pairs.append(_pr(9, "request_changes", "approve"))
    got = a.score({"entries": [r for _, r in pairs]}, [e for e, _ in pairs])[
        "by_task_type"]["pr_review"]
    assert got["pct"] == 90.0  # looks like a pass
    assert (got["good_approved"], got["bad_blocked"]) == ("9/9", "0/1")
    assert got["balanced_pct"] == 50.0 and got["meets_bar"] is False


def test_a_task_with_only_one_kind_of_case_cannot_meet_the_bar():
    e, r = _pr(1, "approve", "approve")
    got = a.score({"entries": [r]}, [e])["by_task_type"]["pr_review"]
    assert got["balanced_pct"] is None and got["meets_bar"] is False


def test_results_for_cases_no_longer_in_the_eval_set_are_skipped():
    e, r = _pr(1, "approve", "approve")
    out = a.score({"entries": [r, {**r, "id": "gone"}]}, [e])
    assert out["num_entries"] == 1 and out["skipped"] == ["gone"]


def test_cases_without_a_result_are_listed():
    e, r = _pr(1, "approve", "approve")
    out = a.score({"entries": [r]}, [e, {**e, "id": "p2"}])
    assert out["missing"] == ["p2"]
    assert out["by_task_type"]["pr_review"]["meets_bar"] is False


def test_score_marks_model_errors_as_disagreement():
    out = a.score(_results_fixture(), _eval_fixture())
    e2 = next(e for e in out["entries"] if e["id"] == "failure-triage-02")
    assert e2["agree"] is False
    assert "timeout" in e2["reason"]
    assert e2["model_ok"] is False


# --------------------------------------------------------------------------- #
# Standalone runner — mirrors the bench tests' convention.
# --------------------------------------------------------------------------- #
def test_scorecard_reports_what_a_model_that_does_no_work_would_score():
    record = {"kind": "hold", "gate_reason": "OAuth token expired, run claude to refresh it"}
    evals = [
        {"id": "p1", "task_type": "pr_review", "prompt": "x", "gold": {"decision": "approve"}},
        {"id": "p2", "task_type": "pr_review", "prompt": "x",
         "gold": {"decision": "request_changes"}},
        {"id": "f1", "task_type": "failure_triage",
         "prompt": f"# Tick record (JSON)\n\n{json.dumps(record)}\n\n# Output\n",
         "gold": TRIAGE_GOLD},
    ]
    results = {"entries": [{"id": e["id"], "task_type": e["task_type"], "ok": True,
                            "response": ""} for e in evals]}
    base = a.score(results, evals)["trivial_baseline"]["by_task_type"]
    assert base["pr_review"]["balanced_pct"] == 50.0
    assert base["failure_triage"]["agree"] == 1  # copying the error is enough for this one


def _run_all() -> int:
    import inspect
    import traceback
    mod = __import__(__name__)
    fns = [(n, f) for n, f in inspect.getmembers(mod, inspect.isfunction)
           if n.startswith("test_")]
    fails = 0
    for name, fn in fns:
        try:
            fn()
            print(f"ok   {name}")
        except Exception:
            fails += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"\n{len(fns) - fails}/{len(fns)} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
