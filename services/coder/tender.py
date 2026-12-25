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
moves on. This decides what gets reviewed and merged, so it is a protected
path (reviewer.PROTECTED_PATH_PREFIXES).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

Runner = Callable[[list[str], Path], "tuple[int, str, str]"]

BRANCH_PREFIX = "auto/coder/"
MAX_REPAIRS = 2
MAX_REVIEWS = 3  # per repair; reviews that crash or abstain
VERDICTS = ("approve", "request_changes", "reject")
_FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE"}
_FIELDS = ("number,url,headRefName,baseRefName,isCrossRepository,mergeable,"
           "statusCheckRollup,autoMergeRequest")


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
        if attempt == 2 or not any(
                _ours(p) and p.get("mergeable") == "UNKNOWN" for p in prs):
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


def _verdict(pr: dict, rows: list[dict], since: float) -> dict | None:
    for row in reversed(rows):
        if (row.get("pr_url") == pr["url"] and row.get("review_decision") in VERDICTS
                and float(row.get("ts", 0)) > since):
            return row
    return None


def _next_step(pr: dict, rows: list[dict], st: dict) -> tuple[str, str] | None:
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
    verdict = _verdict(pr, rows, float(st.get("repaired_at") or 0))
    if verdict is None:
        return "review", "No review verdict on the current version."
    if verdict["review_decision"] == "request_changes":
        return "repair", ("The independent reviewer requested changes:\n"
                          + str(verdict.get("review_reasoning") or ""))
    return None


def plan(prs: list[dict], rows: list[dict], state: dict) -> tuple[dict | None, list[dict]]:
    """(the one action for this tick or None, PRs that newly ran out of
    attempts and need a human)."""
    stuck: list[dict] = []
    for pr in sorted(filter(_ours, prs), key=lambda p: p["number"]):
        st = state.get(str(pr["number"])) or {}
        step = _next_step(pr, rows, st)
        if step is None:
            continue
        action, problem = step
        used, cap = ((st.get("repairs", 0), MAX_REPAIRS) if action == "repair"
                     else (st.get("reviews", 0), MAX_REVIEWS))
        item = {"action": action, "problem": problem, "pr": pr}
        if used < cap:
            return item, stuck
        if not st.get("alerted"):
            stuck.append(item)
    return None, stuck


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
