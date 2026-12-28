#!/usr/bin/env python3
"""Tests for tending open PRs. The two incident tests replay the real state of
#64 and #66 from the 2026-12-23 stall. Runs under pytest or standalone:
`python3 test_tender.py`."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import tender as t

GREEN = [{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}]
RED = [{"name": "test (3.13)", "status": "COMPLETED", "conclusion": "FAILURE",
        "detailsUrl": "https://github.com/x/actions/runs/1/job/2"}]
RUNNING = [{"name": "test", "status": "IN_PROGRESS", "conclusion": ""}]


def pr(n, *, mergeable="MERGEABLE", checks=None, head=None, **kw):
    return {"number": n, "url": f"https://github.com/DolasDev/dolios/pull/{n}",
            "headRefName": head or f"auto/coder/task-{n}", "baseRefName": "main",
            "isCrossRepository": False, "mergeable": mergeable,
            "statusCheckRollup": GREEN if checks is None else checks, **kw}


def reviewed(n, decision="approve", ts=100.0, **kw):
    return {"ts": ts, "pr_url": pr(n)["url"], "review_decision": decision,
            "review_reasoning": "because", **kw}


def test_incident_64_conflicting_and_never_reviewed_gets_repaired():
    act, _ = t.plan([pr(64, mergeable="CONFLICTING")], [], {})
    assert act["action"] == "repair" and act["pr"]["number"] == 64
    assert "conflict" in act["problem"]


def test_incident_66_approved_but_red_gets_repaired():
    act, _ = t.plan([pr(66, checks=RED)], [reviewed(66)], {})
    assert act["action"] == "repair"
    assert "test (3.13)" in act["problem"]


def test_green_unreviewed_pr_gets_reviewed():
    act, _ = t.plan([pr(1)], [], {})
    assert act["action"] == "review"


def test_green_approved_pr_is_left_for_the_human():
    assert t.plan([pr(67)], [reviewed(67)], {}) == (None, [])


def test_requested_changes_are_sent_back_with_the_reasoning():
    act, _ = t.plan([pr(1)], [reviewed(1, "request_changes")], {})
    assert act["action"] == "repair" and "because" in act["problem"]


def test_repaired_pr_needs_a_fresh_review():
    state = {"1": {"repairs": 1, "reviews": 0, "repaired_at": 200.0}}
    act, _ = t.plan([pr(1)], [reviewed(1, ts=100.0)], state)
    assert act["action"] == "review"
    assert t.plan([pr(1)], [reviewed(1, ts=300.0)], state)[0] is None


def test_abstain_is_not_a_verdict():
    assert t.plan([pr(1)], [reviewed(1, "abstain")], {})[0]["action"] == "review"


def test_pending_ci_or_unknown_mergeability_waits():
    assert t.plan([pr(1, checks=RUNNING)], [], {})[0] is None
    assert t.plan([pr(1, mergeable="UNKNOWN")], [], {})[0] is None


def test_other_peoples_prs_are_never_touched():
    """The repo is public: a fork can name its branch auto/coder/anything."""
    fork = pr(1, mergeable="CONFLICTING", isCrossRepository=True)
    bot = pr(2, checks=RED, head="dependabot/x")
    other_base = pr(3, checks=RED, baseRefName="release")
    assert t.plan([fork, bot, other_base], [], {}) == (None, [])


def test_attempts_are_capped_then_escalated_once():
    p = pr(1, checks=RED)
    state = {"1": {"repairs": t.MAX_REPAIRS, "reviews": 0}}
    act, stuck = t.plan([p], [], state)
    assert act is None and [s["pr"]["number"] for s in stuck] == [1]
    state["1"]["alerted"] = True
    assert t.plan([p], [], state) == (None, [])
    _, stuck = t.plan([pr(2)], [], {"2": {"repairs": 0, "reviews": t.MAX_REVIEWS}})
    assert [s["pr"]["number"] for s in stuck] == [2]


def test_oldest_first_and_a_stuck_pr_does_not_block_the_next():
    act, stuck = t.plan([pr(9, checks=RED), pr(5, checks=RED), pr(3, checks=RED)],
                        [], {"3": {"repairs": t.MAX_REPAIRS}})
    assert act["pr"]["number"] == 5 and len(stuck) == 1


def test_list_prs_waits_for_github_to_compute_mergeability():
    import json
    replies = [[pr(1, mergeable="UNKNOWN")], [pr(1)]]
    slept = []
    prs, err = t.list_prs(Path("."), lambda c, w: (0, json.dumps(replies.pop(0)), ""),
                          sleep=slept.append)
    assert err is None and prs[0]["mergeable"] == "MERGEABLE" and len(slept) == 1


def test_list_prs_asks_for_every_field_the_tick_relies_on():
    cmds = []
    t.list_prs(Path("."), lambda c, w: cmds.append(c) or (0, "[]", ""))
    fields = cmds[0][cmds[0].index("--json") + 1].split(",")
    assert set(pr(1)) | {"autoMergeRequest"} <= set(fields)


def test_list_prs_failure_is_reported_not_raised():
    for reply in ((1, "", "boom"), (0, "not json", ""), (0, "{}", "")):
        prs, err = t.list_prs(Path("."), lambda c, w, r=reply: r, sleep=lambda s: None)
        assert prs == [] and err


def test_state_round_trips_and_forgets_closed_prs():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.json"
        assert t.load_state(path) == {}
        t.save_state(path, {"1": {"repairs": 1}, "2": {"repairs": 2}}, open_numbers={2})
        assert t.load_state(path) == {"2": {"repairs": 2}}
        path.write_text("garbage")
        assert t.load_state(path) == {}


def _run_standalone():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {fn.__name__}: {exc!r}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_standalone())
