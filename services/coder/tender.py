#!/usr/bin/env python3
"""Tend the loop's own open PRs before it picks new work.

Why this exists: a PR used to get exactly one review, in the tick that opened
it. On 2026-12-23 cron killed the tick that was building #64 before its
review; #65 then merged and left #64 conflicting, while #66 was approved with
red CI. Nothing ever looked at either again, and the loop idled for days.

`plan()` picks at most one action per tick, oldest PR first:

- conflicting, failing CI, or changes requested → **repair** (dispatch.py
  --repair-branch, in a scratch worktree); a later tick re-reviews it
- green but without a verdict since its last repair → **review**
- approved → leave it: auto-merge has it, or it's held for the human, and the
  daily report lists it

Attempts are capped per PR; past the cap the human is paged once and the loop
moves on.

`diagnose()` explains any open PR, including ones the loop doesn't tend: what
it is waiting for, whose move it is and what to do. The daily report shows it.

This decides what gets reviewed and merged, so it is a protected
path (reviewer.PROTECTED_PATH_PREFIXES).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

Runner = Callable[[list[str], Path], "tuple[int, str, str]"]

BRANCH_PREFIX = "auto/coder/"
DEPENDABOT_LOGIN = "app/dependabot"  # as the gh CLI spells it
MAX_REPAIRS = 2
MAX_REVIEWS = 3  # per repair; reviews that crash or abstain
VERDICTS = ("approve", "request_changes", "reject")
_FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE"}
_FIELDS = ("number,url,title,author,createdAt,headRefName,baseRefName,"
           "isCrossRepository,mergeable,statusCheckRollup,autoMergeRequest")


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #
def list_prs(root: Path, runner: Runner,
             sleep: Callable[[float], None] = time.sleep) -> tuple[list[dict], str | None]:
    """(open PRs, error). GitHub computes `mergeable` lazily, so the first
    query after a quiet spell says UNKNOWN; ask again rather than skip."""
    prs: list[dict] = []
    for attempt in range(3):
        rc, raw, err = runner(["gh", "pr", "list", "--state", "open",
                               "--limit", "100", "--json", _FIELDS], root)
        if rc != 0:
            return [], f"gh pr list failed: {(err or raw).strip()[:200]}"
        try:
            prs = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            prs = None
        if not isinstance(prs, list):
            return [], f"gh pr list returned junk: {raw[:200]}"
        if attempt == 2 or not any(p.get("mergeable") == "UNKNOWN" for p in prs):
            break
        sleep(5)
    return prs, None


def load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path: Path, state: dict, open_numbers: set[int]) -> None:
    """Write state for PRs that are still open."""
    keep = {k: v for k, v in state.items() if k in {str(n) for n in open_numbers}}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(keep, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_rows(log_path: Path) -> list[dict]:
    rows = []
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("review_decision"):
            rows.append(row)
    return rows


# --------------------------------------------------------------------------- #
# Decision
# --------------------------------------------------------------------------- #
def _ours(pr: dict) -> bool:
    # The repo is public, so the branch name alone proves nothing: a fork can
    # call its branch auto/coder/x.
    return (str(pr.get("headRefName") or "").startswith(BRANCH_PREFIX)
            and pr.get("isCrossRepository") is False
            and pr.get("baseRefName") == "main")


def _ci(pr: dict) -> tuple[str, list[dict]]:
    """("red" | "pending" | "green", failing checks)."""
    checks = pr.get("statusCheckRollup") or []
    failed = [c for c in checks
              if (c.get("conclusion") or c.get("state")) in _FAILED]
    if failed:
        return "red", failed
    if any(c.get("status", "COMPLETED") != "COMPLETED"
           or c.get("state") in ("PENDING", "EXPECTED") for c in checks):
        return "pending", []
    return "green", []


def verdict(pr: dict, rows: list[dict], state: dict) -> dict | None:
    """The tick-log row with the latest verdict on the PR's current version,
    i.e. since the loop last repaired it."""
    since = float((state.get(str(pr["number"])) or {}).get("repaired_at") or 0)
    for row in reversed(rows):
        if (row.get("pr_url") == pr["url"] and row.get("review_decision") in VERDICTS
                and float(row.get("ts", 0)) > since):
            return row
    return None


def _next_step(pr: dict, rows: list[dict], state: dict) -> tuple[str, str] | None:
    """(action, problem) this PR needs, or None if it needs nothing now."""
    if pr.get("mergeable") == "CONFLICTING":
        return "repair", "The branch has merge conflicts with main."
    ci, failed = _ci(pr)
    if ci == "red":
        names = "\n".join(
            f"- {c.get('name') or c.get('context')}: "
            f"{c.get('detailsUrl') or c.get('targetUrl') or '(no link)'}" for c in failed)
        return "repair", ("CI is failing on this branch. Read the logs with "
                          "`gh run view --job <job id> --log-failed`.\n" + names)
    if ci == "pending" or pr.get("mergeable") != "MERGEABLE":
        return None
    row = verdict(pr, rows, state)
    if row is None:
        return "review", "No review verdict on the current version."
    if row["review_decision"] == "request_changes":
        return "repair", ("The independent reviewer requested changes:\n"
                          + str(row.get("review_reasoning") or ""))
    return None


def _attempts(action: str, st: dict) -> tuple[int, int]:
    """(attempts used, attempts allowed) for "repair" or "review"."""
    return ((st.get("repairs", 0), MAX_REPAIRS) if action == "repair"
            else (st.get("reviews", 0), MAX_REVIEWS))


def plan(prs: list[dict], rows: list[dict], state: dict) -> tuple[dict | None, list[dict]]:
    """(the one action for this tick or None, PRs that newly ran out of
    attempts and need a human)."""
    stuck: list[dict] = []
    for pr in sorted(filter(_ours, prs), key=lambda p: p["number"]):
        st = state.get(str(pr["number"])) or {}
        step = _next_step(pr, rows, state)
        if step is None:
            continue
        action, problem = step
        used, cap = _attempts(action, st)
        item = {"action": action, "problem": problem, "pr": pr}
        if used < cap:
            return item, stuck
        if not st.get("alerted"):
            stuck.append(item)
    return None, stuck


def diagnose(pr: dict, rows: list[dict], state: dict,
             protected: list[str] | None) -> dict:
    """What an open PR is waiting for: {"cause", "owner", "next_step"}.

    `owner` is "loop", "human" or "ci": who can move the PR with the loop as it
    is today. The loop only acts on its own PRs, so everyone else's belong to
    the human. `protected` lists the protected files the PR touches, or is None
    if they couldn't be determined, which counts as protected (fail closed).

    The loop's own share comes from `_next_step`, the same decision `plan`
    acts on, so the report can't promise a repair the tender won't make.
    """
    def result(cause: str, owner: str, next_step: str) -> dict:
        return {"cause": cause, "owner": owner, "next_step": next_step}

    ci, failed = _ci(pr)
    row = verdict(pr, rows, state)
    decision = row["review_decision"] if row else None
    failing = ", ".join(str(c.get("name") or c.get("context")) for c in failed)

    if pr.get("mergeable") == "CONFLICTING":
        cause = "conflict"
    elif ci == "red":
        cause = "red CI"
    elif ci == "pending":
        return result("CI pending", "ci", "Wait for the checks to finish.")
    elif pr.get("mergeable") != "MERGEABLE":
        return result("unknown", "human", "Open the PR: GitHub hasn't said "
                      "whether it can be merged.")
    elif decision is None:
        cause = "no verdict"
    elif decision == "request_changes":
        cause = "changes requested"
    elif decision != "approve":
        return result("unknown", "human", "Close it or take it over: the "
                      f"reviewer's verdict was {decision}, but it is still open.")
    elif pr.get("autoMergeRequest"):
        return result("unknown", "human", "Open the PR: it is approved, green "
                      "and queued to merge, but GitHub hasn't merged it.")
    elif protected is None:
        return result("approved, held for a human merge", "human",
                      "Merge it if you agree. Its files couldn't be listed, so "
                      "it is treated as protected.")
    elif protected:
        return result("approved, held for a human merge", "human",
                      "Merge it if you agree. It changes protected files: "
                      f"{', '.join(protected)}.")
    else:
        # The tender can't queue merges yet, so for now this is a human's move.
        return result("approved, no auto-merge queued", "human",
                      f"Merge it, or run `gh pr merge {pr['number']} --auto "
                      "--squash`: nothing is queued to merge it.")

    step = _next_step(pr, rows, state) if _ours(pr) else None
    if step:
        action = step[0]
        used, cap = _attempts(action, state.get(str(pr["number"])) or {})
        if used >= cap:
            return result("out of attempts", "human", "Take it over: the loop "
                          f"gave up after {used} {action} attempts ({cause}"
                          f"{': ' + failing if failing else ''}).")
        return result(cause, "loop", {
            "conflict": "Repair: resolve the merge conflicts with main.",
            "red CI": f"Repair: fix the failing checks ({failing}).",
            "changes requested": "Repair: make the changes the reviewer asked for.",
            "no verdict": "Review the current version.",
        }[cause])

    dependabot = (pr.get("author") or {}).get("login") == DEPENDABOT_LOGIN
    whose = "Dependabot PRs" if dependabot else "PRs it didn't open"
    return result(cause, "human", {
        "conflict": ("Comment `@dependabot rebase` on it." if dependabot
                     else "Resolve the merge conflicts with main."),
        "red CI": f"Fix the failing checks ({failing}), or close it.",
        "changes requested": "Make the changes the reviewer asked for, or close it.",
        "no verdict": f"Review and merge it, or close it: the loop doesn't review {whose}.",
    }[cause])


def repair_instructions(pr: dict, problem: str) -> str:
    return (f"You are repairing an open pull request of the autonomous coder: "
            f"{pr['url']} (branch `{pr['headRefName']}`).\n\n"
            f"# What is wrong\n\n{problem}\n\n"
            f"# Your job\n\n"
            f"Fix the cause with the smallest change that keeps the PR's "
            f"original purpose; `gh pr view {pr['number']}` and "
            f"`gh pr diff {pr['number']}` show what it is for. Follow "
            f"PRINCIPLES.md: a bug fix begins with a failing test. Never make "
            f"a check pass by weakening, skipping or deleting it. Run the "
            f"relevant `make *-test` targets and `ruff check services/` "
            f"before you finish. Don't tick or untick proposal checkboxes.")
