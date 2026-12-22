#!/usr/bin/env python3
"""Autonomous proposal decider: approve or abandon a `proposed` proposal.

This replaces the human approval step. A separate claude session with no
shared context from the one that drafted the proposal reads PRINCIPLES.md,
the proposal, and the current pipeline. It returns a structured decision and
a plain-English explanation. tick.py records that explanation in the
tick-log and in the proposal's Decision note, so the daily report can say
*why*.

Approval only starts the work. Each execution PR still goes through the
independent PR reviewer and CI, and PRs that touch protected paths still
wait for a human merge (see reviewer.PROTECTED_PATH_PREFIXES).

A human can still overrule a decision over Matrix: `park <name>` stops the
decider from touching a pending proposal, and `abandon <name>` works on
approved proposals too (see approvals.py).
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

Runner = Callable[[list[str], Path], "tuple[int, str, str]"]

DECISIONS = ("approve", "abandon")
MAX_PROPOSAL_CHARS = 20000
MAX_PRINCIPLES_CHARS = 16000


def _real_runner(cmd: list[str], cwd: Path) -> tuple[int, str, str]:
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def _frontmatter_status(text: str) -> str:
    if not text.startswith("---\n"):
        return ""
    end = text.find("\n---\n", 4)
    for line in text[4:end].splitlines():
        if line.startswith("status:"):
            return line.split(":", 1)[1].split("#")[0].strip()
    return ""


def pipeline_summary(root: Path, repo: str, exclude: str) -> str:
    """One line per other proposal on the repo: status + title. Lets the
    decider weigh WIP and spot duplicates or previously abandoned ideas."""
    lines = []
    for p in sorted((root / "proposals" / repo).glob("*.md")):
        rel = str(p.relative_to(root))
        if p.name.startswith("_") or rel == exclude:
            continue
        text = p.read_text(encoding="utf-8")
        title = next((ln[2:].strip() for ln in text.splitlines()
                      if ln.startswith("# ")), p.stem)
        lines.append(f"- `{_frontmatter_status(text) or '?'}` {p.stem}: {title}")
    return "\n".join(lines) or "(no other proposals)"


def compose_prompt(*, root: Path, proposal_path: str, repo: str) -> str:
    principles_path = root / "PRINCIPLES.md"
    principles = (principles_path.read_text(encoding="utf-8")
                  if principles_path.exists() else "(PRINCIPLES.md missing)")
    proposal = (root / proposal_path).read_text(encoding="utf-8")
    try:
        import prompts as _prompts
        outcomes = _prompts.read_recent_outcomes(root, repo) or "(none yet)"
    except Exception:  # noqa: BLE001 — context only, never fatal
        outcomes = "(unavailable)"
    return _PROMPT.format(
        principles=principles[:MAX_PRINCIPLES_CHARS],
        proposal_path=proposal_path,
        proposal=proposal[:MAX_PROPOSAL_CHARS],
        pipeline=pipeline_summary(root, repo, proposal_path),
        outcomes=outcomes,
    )


def decide(*, root: Path, proposal_path: str, repo: str,
           runner: Runner | None = None) -> dict:
    """Returns {"decision": approve|abandon|abstain, "reasoning": str,
    "principles": [str], "cost_usd": float}. `abstain` means a tooling
    failure, so nothing is changed and the next tick retries."""
    runner = runner or _real_runner
    out = {"decision": "abstain", "reasoning": "", "principles": [],
           "cost_usd": 0.0}
    if not (root / proposal_path).is_file():
        out["reasoning"] = f"proposal not found: {proposal_path}"
        return out
    prompt = compose_prompt(root=root, proposal_path=proposal_path, repo=repo)
    rc, raw, err = runner(["claude", "-p", prompt, "--output-format", "json",
                           "--dangerously-skip-permissions"], root)
    if rc != 0:
        out["reasoning"] = f"claude decider failed (rc={rc}): {(err or raw)[:200]}"
        return out
    try:
        resp = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        out["reasoning"] = f"claude response was not JSON: {raw[:200]}"
        return out
    out["cost_usd"] = float(resp.get("total_cost_usd", 0.0) or 0.0)

    import reviewer as _rv  # same lenient trailing-JSON extraction
    parsed = _rv._extract_decision_json(resp.get("result", "") or "")
    if not parsed or parsed.get("decision") not in DECISIONS:
        out["reasoning"] = ("no valid decision JSON in claude's response: "
                            f"{(resp.get('result') or '')[-300:]}")
        return out
    out["decision"] = parsed["decision"]
    out["reasoning"] = str(parsed.get("reasoning", ""))[:1200]
    principles = parsed.get("principles") or []
    out["principles"] = [str(p)[:80] for p in principles][:6] \
        if isinstance(principles, list) else []
    return out


_PROMPT = """You are the autonomous decision-maker for the Dolios autonomous-coder. A human used to approve or abandon each proposal; that is now your job. Another session wrote this proposal and you share no context with it, so judge it on its merits.

Read every file you need (the repo is your working directory). Do NOT edit any file, run git, or open PRs; just decide.

# Principles and mission (consult these first; they outrank your own preferences)

{principles}

# The proposal to decide: `{proposal_path}`

{proposal}

# Other proposals on this repo (status, name, title)

{pipeline}

# Recent closed-proposal outcomes (what earlier experiments actually showed)

{outcomes}

# How to decide

Approve when the proposal:
- serves the mission and the current strategic priorities,
- is a real experiment: falsifiable hypothesis, a baseline (or a first chunk that sets one up), and a measurement plan,
- is a small batch: few chunks, each one PR-sized and reversible,
- doesn't duplicate an active proposal or repeat an abandoned idea without new evidence,
- is worth its cost and risk next to the other work in flight (limit WIP).

Abandon when it fails any of those in a way that can't be fixed with small edits. An abandoned proposal's gap may get redrafted later, so explain what a better proposal would need.

Prefer evidence over opinion, and the cheaper test when directions compete. Don't approve something just because it is well written.

# Output

Your reasoning is shown to the human owner in a daily report. Write 2-4 plain-English sentences: what the proposal does, why you decided as you did, and the main risk or condition. Name the principles your decision rests on.

End your response with EXACTLY one line of JSON, on its own line:

{{"decision": "approve", "reasoning": "...", "principles": ["Small batches", "Mission: evidence over opinion"]}}

`decision` must be "approve" or "abandon". The JSON line MUST be the last line of your output."""
