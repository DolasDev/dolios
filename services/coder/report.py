#!/usr/bin/env python3
"""Daily progress report for the autonomous-coder, sent over Matrix.

The owner no longer approves proposals by hand; the loop decides on its own
(decider.py). This report is how they keep oversight. Once a day it explains
what the loop did and *why*:

- every decision it made, with the decider's or reviewer's reasoning and the
  principles cited,
- the work each tick picked and the picker's rationale,
- what merged, and for every open PR why it's waiting, whose move it is and
  what to do next (tender.diagnose),
- changes the loop made to how it steers itself (PRINCIPLES.md, picker,
  prompts, decider, auditor, proposal process),
- problems: errors grouped by signature, and capacity holds.

Deterministic, with no LLM: every "why" is quoted from the tick log or the
proposal files. This module is a protected path, so the loop can't edit the
human's view of it without a human merge.

Usage:
    python3 report.py               # compose + send to MATRIX_ALERT_ROOM
    python3 report.py --dry-run     # print only
    python3 report.py --hours 48    # wider window
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOLIOS_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

import chunks as ch  # noqa: E402
import reviewer  # noqa: E402
import tender  # noqa: E402

DEFAULT_LOG = DOLIOS_ROOT / ".dolios" / "tick-log.jsonl"

# Files that steer the loop's direction. They're unprotected on purpose, so
# the report calls out every change to them.
DIRECTION_PATHS = (
    "PRINCIPLES.md",
    "services/coder/backlog.py",
    "services/coder/prompts.py",
    "services/coder/decider.py",
    "services/coder/approvals.py",
    "services/auditor/",
    "proposals/README.md",
    "proposals/_template.md",
    "employees/",
    "infra/hermes/memories/",
    "infra/hermes/skills/",
)

QUIET_KINDS = {"hold", "empty"}
# Holds that are the gate doing its job (pacing / budget). Any other hold is a
# fault (e.g. expired credentials) and is reported as a problem. Mirrors
# watchdog._NEUTRAL_HOLD_MARKERS.
NEUTRAL_HOLD_MARKERS = ("pace target", "budget exhausted", "at cap", "used >=")
ERROR_KINDS = {"preflight_error", "picker_error", "sync_error", "error"}
REASON_MAX = 360

Runner = Callable[[list[str], Path], "tuple[int, str, str]"]


def _real_runner(cmd: list[str], cwd: Path) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                           timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return r.returncode, r.stdout, r.stderr


def _clip(text: str | None, n: int = REASON_MAX) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _neutral_hold(r: dict) -> bool:
    reason = str(r.get("gate_reason") or "")
    return any(m in reason for m in NEUTRAL_HOLD_MARKERS)


def _proposal_of(r: dict) -> str | None:
    """proposal_id, or recovered from the picker rationale for tick rows
    written before tick.py recorded it."""
    if r.get("proposal_id"):
        return r["proposal_id"]
    m = re.search(r"proposal '([^']+)'", str(r.get("rationale") or ""))
    return m.group(1) if m else None


def _collapse(lines: list[str]) -> list[str]:
    """Identical lines (e.g. the same blocked chunk every tick) → one line
    with a count, first-seen order kept."""
    counts = Counter(lines)
    out, seen = [], set()
    for ln in lines:
        if ln in seen:
            continue
        seen.add(ln)
        out.append(ln if counts[ln] == 1 else f"{ln} (×{counts[ln]})")
    return out


def _short(proposal_id: str | None) -> str:
    """`dolios/2026-12-22-local-model-utilization` → `local-model-utilization`."""
    tail = (proposal_id or "?").rsplit("/", 1)[-1]
    parts = tail.split("-", 3)
    return parts[3] if len(parts) == 4 and parts[0].isdigit() else tail


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #
def read_ticks(log_path: Path, since: float) -> list[dict]:
    if not log_path.exists():
        return []
    rows = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("ts", 0) >= since:
            rows.append(rec)
    return rows


def pipeline(root: Path) -> list[dict]:
    """Every proposal's status and chunk progress, read from disk."""
    out = []
    for p in sorted((root / "proposals").glob("*/*.md")):
        if p.name.startswith("_"):
            continue
        text = p.read_text(encoding="utf-8")
        status = ""
        if text.startswith("---\n"):
            for line in text[4:text.find("\n---\n", 4)].splitlines():
                if line.startswith("status:"):
                    status = line.split(":", 1)[1].split("#")[0].strip()
        chunks = ch.parse_chunks(text)
        out.append({"slug": _short(p.stem), "path": str(p.relative_to(root)),
                    "status": status, "done": sum(c.done for c in chunks),
                    "total": len(chunks)})
    return out


def parked(root: Path) -> set[str]:
    try:
        state = json.loads((root / ".dolios" / "approvals-state.json").read_text())
    except (OSError, ValueError):
        return set()
    return set(state.get("parked", []) or [])


def gh_prs(root: Path, runner: Runner, since_iso: str) -> dict:
    """Open and recently merged PRs. Failures give empty lists plus a note,
    so a GitHub outage never blocks the report."""
    open_prs, error = tender.list_prs(root, runner)
    out = {"open": open_prs, "merged": [], "error": _clip(error, 160) or None}
    rc, raw, _ = runner(["gh", "pr", "list", "--state", "merged", "--limit", "50",
                         "--search", f"merged:>={since_iso}", "--json",
                         "number,title,url,headRefName,createdAt,mergedAt"], root)
    try:
        out["merged"] = json.loads(raw) if rc == 0 else []
    except (json.JSONDecodeError, ValueError):
        out["merged"] = []
    return out


def _hours_open(pr: dict, now: float) -> str:
    try:
        opened = datetime.fromisoformat(str(pr.get("createdAt"))).timestamp()
    except ValueError:
        return "open for an unknown time"
    return f"open {max(0, now - opened) / 3600:.0f} h"


def open_pr_lines(root: Path, runner: Runner, prs: list[dict], rows: list[dict],
                  state: dict, now: float) -> list[str]:
    """Cause, hours open, verdict and next step for every open PR, the
    human's own moves first. `rows` is the whole tick log, not just today's:
    a stuck PR's verdict is usually older than the report window."""
    who = {"human": "Your move", "loop": "The loop's move", "ci": "Waiting on CI"}
    found = []
    for pr in prs:
        files = reviewer.pr_changed_files(pr["url"], root, runner)
        protected = None if files is None else reviewer.protected_files(files)
        d = tender.diagnose(pr, rows, state, protected)
        row = tender.verdict(pr, rows, state)
        found.append((list(who).index(d["owner"]), pr["number"], (
            f"• PR #{pr['number']} {_clip(pr.get('title'), 120)} ({pr['url']})\n"
            f"    {d['cause']} · {_hours_open(pr, now)} · "
            f"reviewer: {row['review_decision'] if row else 'no verdict'}\n"
            f"    {who[d['owner']]}: {_clip(d['next_step'])}")))
    return [line for _, _, line in sorted(found)]


def direction_commits(root: Path, runner: Runner, since_iso: str) -> list[str]:
    """`<sha> <subject> (<files>)` for commits on main that touched the
    loop's steering files during the window."""
    rc, raw, _ = runner(["git", "log", "origin/main", f"--since={since_iso}",
                         "--name-only", "--format=@@%h %s"], root)
    if rc != 0:
        return []
    commits, cur = [], None
    for line in raw.splitlines():
        if line.startswith("@@"):
            cur = {"head": line[2:], "files": []}
            commits.append(cur)
        elif line.strip() and cur is not None:
            cur["files"].append(line.strip())
    out = []
    for c in commits:
        hit = [f for f in c["files"] if f.startswith(DIRECTION_PATHS)]
        if hit:
            out.append(f"{c['head']} ({', '.join(hit[:4])}"
                       f"{', …' if len(hit) > 4 else ''})")
    return out


# --------------------------------------------------------------------------- #
# Composition
# --------------------------------------------------------------------------- #
def _tick_line(r: dict) -> str | None:
    kind = r.get("kind")
    pr = r.get("pr_url") or r.get("decision_pr_url")
    pr_s = f" → {pr}" if pr else ""
    if kind == "decide":
        verb = r.get("decision")
        if verb not in ("approve", "abandon"):
            return None  # reported under Problems
        why = _clip(r.get("decision_reasoning"))
        pr_list = r.get("decision_principles") or []
        principles = f" [Principles: {', '.join(pr_list)}]" if pr_list else ""
        label = "Approved" if verb == "approve" else "Abandoned"
        return f"• {label} proposal `{_short(_proposal_of(r))}`: {why}{principles}{pr_s}"
    if kind in QUIET_KINDS or kind in ERROR_KINDS:
        return None
    if kind == "execute" and "OPEN PR" in str(r.get("dispatch_error") or ""):
        m = re.search(r"OPEN PR #(\d+)", str(r["dispatch_error"]))
        return (f"• Skipped `{_short(_proposal_of(r))}`: its PR "
                f"#{m.group(1) if m else '?'} is still open.")
    what = {
        "execute": f"Implemented a chunk of `{_short(_proposal_of(r))}`",
        "propose": "Drafted a proposal",
        "remeasure": "Re-measured a finished proposal",
        "audit": "Audited repo health",
        "reflect": "Reflected on the past week",
        "tend": ("Repaired an open PR" if r.get("tend_action") == "repair"
                 else "Reviewed an open PR"),
    }.get(kind, f"Ran `{kind}`")
    line = f"• {what}. Why this: {_clip(r.get('rationale'), 200)}{pr_s}"
    if r.get("review_decision"):
        line += (f"\n    Reviewer: {r['review_decision']}: "
                 f"{_clip(r.get('review_reasoning'), 240)}")
    if r.get("merge_held"):
        line += "\n    Held for your merge (protected paths)."
    if r.get("dispatch_error") and "OPEN PR" not in str(r["dispatch_error"]):
        line += f"\n    Failed: {_clip(r['dispatch_error'], 200)}"
    return line


def _problem_signature(r: dict) -> str | None:
    kind = r.get("kind")
    if kind == "hold":
        return None if _neutral_hold(r) else \
            f"hold (not pacing, a fault): {_clip(r.get('gate_reason'), 140)}"
    if kind == "decide" and r.get("decision") not in ("approve", "abandon"):
        return f"decide: {_clip(r.get('error'), 140)}"
    if r.get("error") or kind in ERROR_KINDS:
        return f"{kind}: {_clip(r.get('error'), 140)}"
    err = str(r.get("dispatch_error") or "")
    if err and "OPEN PR" not in err:
        return f"{kind} dispatch: {_clip(err, 140)}"
    return None


def compose(*, ticks: list[dict], props: list[dict], parked_paths: set[str],
            prs: dict, open_prs: list[str], steering: list[str], hours: int,
            today: str) -> str:
    acted = [r for r in ticks if r.get("kind") not in QUIET_KINDS]
    holds = [r for r in ticks if r.get("kind") == "hold" and _neutral_hold(r)]
    decisions = [r for r in ticks if r.get("kind") == "decide"
                 and r.get("decision") in ("approve", "abandon")]
    opened = [r for r in ticks if r.get("pr_url") and r.get("kind") != "tend"]
    cost = sum(float(r.get("cost_usd") or 0) + float(r.get("review_cost_usd") or 0)
               for r in ticks)
    problems = Counter(s for s in map(_problem_signature, ticks) if s)

    L = [f"📋 Dolios coder: daily report ({today}, last {hours}h)", ""]
    L.append(f"{len(ticks)} ticks · {len(acted)} did work · {len(decisions)} "
             f"decisions · {len(opened)} PRs opened · {len(prs['merged'])} merged · "
             f"{len(holds)} pacing holds · {sum(problems.values())} problems · "
             f"~${cost:.2f} notional (subscription, $0 real)")
    if not ticks:
        L.append("⚠ No ticks logged in this window. Is the cron running?")

    lines = _collapse([x for x in map(_tick_line, ticks) if x])
    L += ["", "What it did, and why"] + (lines or ["• Nothing beyond holds/quiet ticks."])

    if prs["merged"]:
        L += ["", "Merged"] + [f"• #{p['number']} {p['title']}" for p in prs["merged"]]

    needs = list(open_prs)
    for pp in props:
        if pp["path"] in parked_paths and pp["status"] == "proposed":
            needs.append(f"• Parked by you: `{pp['slug']}` (the decider won't "
                         "touch it until you unpark it).")
    if prs.get("error"):
        needs.append(f"• Couldn't list PRs: {prs['error']}")
    if needs:
        L += ["", "Needs you"] + needs

    if steering:
        L += ["", "Self-direction changes (the loop changed how it steers itself)"]
        L += [f"• {c}" for c in steering]

    if problems or holds:
        L += ["", "Problems & holds"]
        L += [f"• {n}× {sig}" for sig, n in problems.most_common(6)]
        if holds:
            last = holds[-1]
            L.append(f"• {len(holds)}× capacity hold, pacing as designed (last: "
                     f"{_clip(last.get('gate_reason'), 120)})")

    by_status = Counter(p["status"] for p in props)
    active = [p for p in props if p["status"] in ("approved", "implementing")]
    prog = ", ".join(f"{p['slug']} {p['done']}/{p['total']}" for p in active)
    L += ["", f"Pipeline: {by_status.get('proposed', 0)} proposed · "
              f"{len(active)} active ({prog or 'none'}) · "
              f"{by_status.get('done', 0)} done · {by_status.get('abandoned', 0)} abandoned"]
    L.append("Override any time: reply `abandon <name>` (also vetoes an "
             "approval) or `park <name>`.")
    return "\n".join(L)


def build(*, root: Path = DOLIOS_ROOT, log_path: Path = DEFAULT_LOG,
          hours: int = 24, runner: Runner | None = None,
          now: float | None = None) -> str:
    runner = runner or _real_runner
    now = now or time.time()
    since = now - hours * 3600
    since_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
    runner(["git", "fetch", "-q", "origin", "main"], root)
    prs = gh_prs(root, runner, since_iso[:10])
    return compose(
        ticks=read_ticks(log_path, since),
        props=pipeline(root),
        parked_paths=parked(root),
        prs=prs,
        open_prs=open_pr_lines(
            root, runner, prs["open"], tender.read_rows(log_path),
            tender.load_state(root / ".dolios" / "tend-state.json"), now),
        steering=direction_commits(root, runner, since_iso),
        hours=hours,
        today=time.strftime("%Y-%m-%d", time.gmtime(now)),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Daily autonomous-coder report.")
    ap.add_argument("--dry-run", action="store_true", help="print, don't send")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--root", default=str(DOLIOS_ROOT))
    ap.add_argument("--log", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    text = build(root=root, hours=args.hours,
                 log_path=Path(args.log) if args.log else root / ".dolios" / "tick-log.jsonl")
    print(text)
    if args.dry_run:
        return 0
    import watchdog as _wd
    send = _wd.matrix_sender_from_env()
    if not send:
        print("report: Matrix env missing; printed only", file=sys.stderr)
        return 1
    return 0 if send(text) else 1


if __name__ == "__main__":
    sys.exit(main())
