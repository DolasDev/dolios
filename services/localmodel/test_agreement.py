#!/usr/bin/env python3
"""Tests for the agreement scorer.

Exercise each task-type scorer's parse path (clean JSON, prose-wrapped JSON,
no JSON, non-matching verdict) and the aggregation, so changes to the scorer
can't silently shift reported agreement numbers.

Run with pytest or standalone: `python3 services/localmodel/test_agreement.py`.
"""

from __future__ import annotations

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


# --------------------------------------------------------------------------- #
# score_failure_triage
# --------------------------------------------------------------------------- #
def test_failure_triage_agrees_on_shared_keyword():
    gold = {"kind": "audit",
            "signature": 'audit: {"ok": false, "error": "no such directory: /home/x"}'}
    resp = '{"label": "missing directory /home/x"}'
    s = a.score_failure_triage(resp, gold)
    assert s["agree"] is True
    assert "directory" in s["reason"]


def test_failure_triage_matches_kind_word():
    gold = {"kind": "sync_error",
            "signature": "sync_error: foreign dirt blocks sync: ['a', 'b']"}
    resp = '{"label": "sync_error during preflight"}'
    s = a.score_failure_triage(resp, gold)
    assert s["agree"] is True


def test_failure_triage_disagrees_when_label_unrelated():
    gold = {"kind": "merge_error",
            "signature": "merge_error: GraphQL: Pull request is in clean status"}
    # Response is about rate-limiting — none of the salient keywords
    # (merge_error, merge, graphql) overlap.
    resp = '{"label": "ratelimit hit"}'
    s = a.score_failure_triage(resp, gold)
    assert s["agree"] is False


def test_failure_triage_kind_stem_matches_prose():
    # The watchdog's machine-readable `merge_error` kind should still match a
    # prose label that spells the concept as "merge" — the model's job is to
    # name the root cause in natural English, not to echo the kind verbatim.
    gold = {"kind": "merge_error",
            "signature": "merge_error: GraphQL: Pull request is in clean status "
                         "(enablePullRequestAutoMerge)"}
    resp = '{"label": "pr merge blocked by github auto-merge status"}'
    s = a.score_failure_triage(resp, gold)
    assert s["agree"] is True
    assert "merge" in s["reason"]


def test_failure_triage_falls_back_to_full_response_without_json():
    # Some responses skip the JSON wrapper. We still score the free text.
    gold = {"kind": "hold",
            "signature": "hold: capacity gate holds: token expired"}
    resp = "The capacity gate held because the token had expired"
    s = a.score_failure_triage(resp, gold)
    assert s["agree"] is True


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
         "gold": {"kind": "audit",
                  "signature": 'audit: no such directory: /x'}},
        {"id": "failure-triage-02", "task_type": "failure_triage",
         "gold": {"kind": "execute",
                  "signature": "execute: subprocess git checkout"}},
    ]


def test_score_aggregates_by_task_type():
    out = a.score(_results_fixture(), _eval_fixture())
    assert out["overall"] == {"agree": 3, "n": 5, "pct": 60.0}
    by_tt = out["by_task_type"]
    assert by_tt["pr_review"] == {"n": 2, "agree": 1, "pct": 50.0,
                                   "parse_failures": 0}
    assert by_tt["proposal_decision"] == {"n": 1, "agree": 1, "pct": 100.0,
                                           "parse_failures": 0}
    assert by_tt["failure_triage"] == {"n": 2, "agree": 1, "pct": 50.0,
                                        "parse_failures": 0}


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
    evals = [
        {"id": "p1", "task_type": "pr_review", "prompt": "x", "gold": {"decision": "approve"}},
        {"id": "d1", "task_type": "proposal_decision", "prompt": "x",
         "gold": {"decision": "abandoned"}},
        {"id": "f1", "task_type": "failure_triage", "prompt": "tick: git push failed",
         "gold": {"signature": "execute: git push", "kind": "execute"}},
    ]
    results = {"entries": [{"id": e["id"], "task_type": e["task_type"], "ok": True,
                            "response": ""} for e in evals]}
    base = a.score(results, evals)["trivial_baseline"]
    assert base["overall"] == {"agree": 2, "n": 3, "pct": 66.67}
    assert base["by_task_type"]["proposal_decision"]["agree"] == 0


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
