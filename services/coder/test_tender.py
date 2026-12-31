#!/usr/bin/env python3
"""Tests for tending open PRs. The two incident tests replay the real state of
#64 and #66 from the 2026-12-23 stall. Runs under pytest or standalone:
`python3 test_tender.py`."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import reviewer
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
    replies = [[pr(1, mergeable="UNKNOWN")], [pr(1)]]
    slept = []
    prs, err = t.list_prs(Path("."), lambda c, w: (0, json.dumps(replies.pop(0)), ""),
                          sleep=slept.append)
    assert err is None and prs[0]["mergeable"] == "MERGEABLE" and len(slept) == 1


def test_list_prs_asks_for_every_field_the_tick_relies_on():
    cmds = []
    t.list_prs(Path("."), lambda c, w: cmds.append(c) or (0, "[]", ""))
    fields = cmds[0][cmds[0].index("--json") + 1].split(",")
    assert set(pr(1)) | {"autoMergeRequest", "author", "title", "createdAt"} <= set(fields)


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


# --------------------------------------------------------------------------- #
# diagnose()
# --------------------------------------------------------------------------- #
def diag(p, rows=(), state=None, protected=()):
    d = t.diagnose(p, list(rows), state or {}, protected)
    assert set(d) == {"cause", "owner", "next_step"} and d["next_step"]
    return d["cause"], d["owner"], d["next_step"]


def test_backtest_names_owner_and_next_step_for_the_8_stuck_prs():
    """`prs.backtest_correct`: the PRs that got stuck in the 30 days before
    2026-12-30, as they stood 24 h after opening."""
    path = Path(__file__).resolve().parent / "testdata" / "stuck_prs.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["prs"]
    assert len(cases) == 8
    misses = []
    for c in cases:
        got = t.diagnose(c["pr"], c["rows"], {}, reviewer.protected_files(c["files"]))
        want = c["expected"]
        if not (got["cause"] == want["cause"] and got["owner"] == want["owner"]
                and got["next_step"].lower().startswith(want["next_step"])):
            misses.append((c["pr"]["number"], got))
    print(f"prs.backtest_correct: {len(cases) - len(misses)} of {len(cases)}")
    assert not misses, misses


def test_diagnose_the_loops_own_repairs_and_reviews():
    assert diag(pr(1, mergeable="CONFLICTING"))[:2] == ("conflict", "loop")
    cause, owner, step = diag(pr(1, checks=RED), [reviewed(1)])
    assert (cause, owner) == ("red CI", "loop") and "test (3.13)" in step
    assert diag(pr(1), [reviewed(1, "request_changes")])[:2] == ("changes requested", "loop")
    assert diag(pr(1))[:2] == ("no verdict", "loop")
    # A verdict on the version before the repair doesn't count.
    assert diag(pr(1), [reviewed(1, ts=100.0)],
                {"1": {"repairs": 1, "repaired_at": 200.0}})[0] == "no verdict"


def test_diagnose_pending_ci_is_nobodys_move():
    assert diag(pr(1, checks=RUNNING))[:2] == ("CI pending", "ci")


def test_diagnose_approved_prs():
    cause, owner, step = diag(pr(1), [reviewed(1)], protected=[".github/x.yml"])
    assert (cause, owner) == ("approved, held for a human merge", "human")
    assert ".github/x.yml" in step
    # Files unknown: fail closed.
    assert diag(pr(1), [reviewed(1)], protected=None)[0] == "approved, held for a human merge"
    assert diag(pr(1), [reviewed(1)], protected=[])[:2] == (
        "approved, no auto-merge queued", "human")


def test_diagnose_out_of_attempts_goes_to_the_human():
    cause, owner, step = diag(pr(1, checks=RED), state={"1": {"repairs": t.MAX_REPAIRS}})
    assert (cause, owner) == ("out of attempts", "human")
    assert "red CI" in step and "test (3.13)" in step
    assert diag(pr(1), state={"1": {"reviews": t.MAX_REVIEWS}})[0] == "out of attempts"


def test_diagnose_unexplained_prs_go_to_the_human():
    for p, rows in ((pr(1, mergeable="UNKNOWN"), []),
                    (pr(1), [reviewed(1, "reject")]),
                    (pr(1, autoMergeRequest={"mergeMethod": "SQUASH"}), [reviewed(1)])):
        assert diag(p, rows)[:2] == ("unknown", "human")


def test_diagnose_never_gives_the_loop_a_pr_it_does_not_tend():
    bot = {"author": {"login": "app/dependabot"}, "head": "dependabot/x"}
    assert "@dependabot rebase" in diag(pr(1, mergeable="CONFLICTING", **bot))[2]
    fork = {"isCrossRepository": True}
    for kw in (bot, fork, {"head": "feature/x"}):
        for state in ({"mergeable": "CONFLICTING"}, {"checks": RED}, {}):
            assert diag(pr(1, **{**kw, **state}))[1] == "human"
        assert diag(pr(1, **kw), [reviewed(1, "request_changes")])[1] == "human"


def test_diagnose_agrees_with_plan():
    """The loop owns a PR exactly when plan() would act on it."""
    for mergeable in ("MERGEABLE", "CONFLICTING", "UNKNOWN"):
        for checks in (GREEN, RED, RUNNING):
            for decision in (None, *t.VERDICTS):
                for st in ({}, {"repairs": t.MAX_REPAIRS, "reviews": t.MAX_REVIEWS}):
                    p = pr(1, mergeable=mergeable, checks=checks)
                    rows = [reviewed(1, decision)] if decision else []
                    action, _ = t.plan([p], rows, {"1": st})
                    assert (diag(p, rows, {"1": st})[1] == "loop") == (action is not None)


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
