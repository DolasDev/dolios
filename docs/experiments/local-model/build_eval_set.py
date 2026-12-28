#!/usr/bin/env python3
"""Build the local-model eval set from the loop's own history.

Three task types, each mirroring something the autonomous-coder already asks
Claude to do:

  1. `pr_review`          — one entry per PR the loop opened & auto-reviewed.
                            Prompt is the exact `reviewer._compose_review_prompt`
                            output (title/body/diff fetched via `gh` at build
                            time). Gold is the historical `review_decision` +
                            `review_reasoning` that Claude returned.
  2. `proposal_decision`  — one entry per proposal file in `proposals/dolios/`
                            that carries a `Decision (...)` note. Prompt is
                            `decider.compose_prompt` over the proposals as
                            they stood on the day of the decision. Gold is the
                            recorded approved/abandoned verdict.
  3. `failure_triage`     — one entry per *distinct* tick-failure signature
                            (`watchdog.failure_signature`). Prompt asks the
                            model for a one-line root-cause label. Gold is the
                            watchdog's stable signature; agreement is "the
                            model's label mentions the signature's key phrase."

Why commit the *built* JSONL, not just the script: the eval set must be stable
across runs, and the inputs (gh API, tick-log) drift. The script re-fetches
and overwrites `eval_set.jsonl`; `git diff` shows what moved. Run it manually
when the loop has accumulated new history worth including.

Usage:
    python3 docs/experiments/local-model/build_eval_set.py           # writes eval_set.jsonl
    python3 docs/experiments/local-model/build_eval_set.py --dry-run # prints a summary, no writes
    python3 docs/experiments/local-model/build_eval_set.py --reuse   # keep the recorded entries,
                                                                     # redo planted cases + rubrics
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "eval_set.jsonl"
TICK_LOG = ROOT / ".dolios" / "tick-log.jsonl"

# Make reviewer/decider importable so the eval-set prompts are byte-identical
# to what the loop actually sends.
sys.path.insert(0, str(ROOT / "services" / "coder"))
sys.path.insert(0, str(ROOT / "services" / "usage-gate"))


def _tick_rows(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _gh(args: list[str]) -> tuple[int, str]:
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    return r.returncode, r.stdout if r.returncode == 0 else r.stderr


def _pr_number(url: str) -> str:
    import re
    m = re.search(r"/pull/(\d+)", url)
    return m.group(1) if m else ""


def build_pr_review_entries(rows: list[dict]) -> list[dict]:
    """One entry per unique PR that got an auto-review decision in tick-log."""
    import reviewer  # type: ignore
    seen: dict[str, dict] = {}
    for row in rows:
        url = row.get("pr_url")
        decision = row.get("review_decision")
        if not (url and decision):
            continue
        seen.setdefault(url, row)  # first mention wins — stable ordering

    entries: list[dict] = []
    for url, row in sorted(seen.items(), key=lambda kv: int(_pr_number(kv[0]) or 0)):
        pr = _pr_number(url)
        # Fetch title/body/branch + diff from gh. If either call fails, record
        # the error and skip — honest about what we could and couldn't build.
        rc_v, meta_raw = _gh(["pr", "view", pr, "--repo", "DolasDev/dolios",
                              "--json", "title,body,headRefName,additions,deletions"])
        rc_d, diff = _gh(["pr", "diff", pr, "--repo", "DolasDev/dolios"])
        if rc_v != 0 or rc_d != 0:
            entries.append({
                "id": f"pr-review-{pr}",
                "task_type": "pr_review",
                "source": f".dolios/tick-log.jsonl @ {row.get('iso')}",
                "build_error": (meta_raw or diff or "gh call failed").strip()[:200],
            })
            continue
        try:
            meta = json.loads(meta_raw)
        except json.JSONDecodeError:
            meta = {}
        prompt = reviewer._compose_review_prompt(meta, diff)
        entries.append({
            "id": f"pr-review-{pr}",
            "task_type": "pr_review",
            "source": f".dolios/tick-log.jsonl @ {row.get('iso')}",
            "pr_url": url,
            "prompt": prompt,
            "gold": {
                "decision": row["review_decision"],
                "reasoning": row.get("review_reasoning", ""),
            },
            "meta": {
                "additions": meta.get("additions"),
                "deletions": meta.get("deletions"),
                "head": meta.get("headRefName"),
            },
        })
    return entries


# Match lines like:
#   > **Decision (human, 2026-11-16): approved.** ...
#   > **Decision (human, 2026-12-07, via Matrix): abandoned.** ...
_DECISION_RE = None


def _extract_decision(text: str) -> tuple[str, str] | None:
    """Return (verdict, full_sentence) or None. `verdict` is the first word
    after the colon, lowercased, with the trailing period stripped
    (e.g. `approved`, `abandoned`, `apache-2.0`)."""
    import re
    global _DECISION_RE
    if _DECISION_RE is None:
        _DECISION_RE = re.compile(r"\*\*Decision \([^)]*\):\s*([^.*]+)\.\*\*\s*(.*)",
                                   re.DOTALL)
    for line in text.splitlines():
        line = line.lstrip("> ").strip()
        m = _DECISION_RE.search(line)
        if m:
            verdict = m.group(1).strip().lower().split(",")[0]
            return verdict, m.group(0)
    return None


def pre_decision_text(text: str) -> str:
    """The proposal as the decider saw it: no verdict, no progress, no result.

    Files on main carry the answer (Decision note, `status:`, ticked boxes,
    Outcome), so a prompt built from them as-is lets a model score well by
    copying."""
    import re
    text = re.sub(r"^status:.*$", "status: proposed", text, count=1, flags=re.M)
    text = re.sub(r"^(approved|done):(\s*).*$", r"\1:\2null", text, flags=re.M)
    text = re.sub(r"^> \*\*Decision \([^\n]*\n(?:>[^\n]*\n)*\n?", "", text, flags=re.M)
    text = re.sub(r"^(\s*- )\[[xX]\]", r"\1[ ]", text, flags=re.M)
    return re.sub(r"^## Outcome\b.*?(?=^## |\Z)", "## Outcome\n\n> TBD\n\n", text,
                  flags=re.M | re.S)


def _date(text: str, key: str) -> str | None:
    import re
    m = re.search(rf"^{key}:\s*(\d{{4}}-\d\d-\d\d)", text, re.M)
    return m.group(1) if m else None


def _decision_date(text: str) -> str | None:
    """From the Decision note, since abandoned proposals have no `approved:`."""
    import re
    m = re.search(r"\*\*Decision \([^)]*?(\d{4}-\d\d-\d\d)", text)
    return m.group(1) if m else _date(text, "approved")


def as_of(text: str, day: str) -> str | None:
    """Another proposal as it stood on `day`, or None if it didn't exist yet.

    Later outcomes can give the answer away: a proposal that superseded the
    target, say. Same-day decisions and results are hidden, because dates
    alone can't show which came first."""
    import re
    opened, done = _date(text, "opened"), _date(text, "done")
    decided = _decision_date(text) or done
    if opened and opened > day:
        return None
    if not decided or decided >= day:
        return pre_decision_text(text)
    if done and done >= day:
        text = re.sub(r"^status:.*$", "status: approved", text, count=1, flags=re.M)
        text = re.sub(r"^done:(\s*).*$", r"done:\1null", text, count=1, flags=re.M)
        return re.sub(r"^## Outcome\b.*?(?=^## |\Z)", "## Outcome\n\n> TBD\n\n",
                      text, flags=re.M | re.S)
    return text


def _text_before_decision(root: Path, rel: str) -> str:
    """The last committed version still marked `proposed`, else the first one.

    Approvals sometimes amend the body, so stripping today's file isn't
    enough. Falls back to today's file when there is no git history."""
    import re

    def git(*args: str) -> str:
        r = subprocess.run(["git", "-C", str(root), *args],
                           capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""

    versions = [git("show", f"{sha}:{rel}")
                for sha in git("log", "--format=%H", "--", rel).split()]
    versions = [v for v in versions if v]
    for text in versions:  # newest first
        if re.search(r"^status:\s*proposed\b", text, re.M) and not _extract_decision(text):
            return text
    return versions[-1] if versions else (root / rel).read_text(encoding="utf-8")


def build_proposal_decision_entries(root: Path = ROOT) -> list[dict]:
    """One entry per proposal file that carries a `Decision (...)` note.

    Each prompt is composed from a scratch copy of the proposals, rewound to
    the day of the decision: the target has its pre-decision text, and the
    others show only what was known by then. PRINCIPLES.md is today's."""
    import shutil
    import tempfile

    import decider  # type: ignore
    entries: list[dict] = []
    for path in sorted((root / "proposals" / "dolios").glob("*.md")):
        if path.name.startswith("_"):
            continue
        text = path.read_text(encoding="utf-8")
        parsed = _extract_decision(text)
        if parsed is None:
            continue
        verdict, full = parsed
        day = _decision_date(text)
        rel = path.relative_to(root).as_posix()
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            shutil.copy(root / "PRINCIPLES.md", scratch / "PRINCIPLES.md")
            (scratch / rel).parent.mkdir(parents=True)
            for other in path.parent.glob("*.md"):
                then = as_of(other.read_text(encoding="utf-8"), day) if day else None
                if then is not None:
                    (scratch / other.relative_to(root)).write_text(then, encoding="utf-8")
            (scratch / rel).write_text(pre_decision_text(_text_before_decision(root, rel)),
                                       encoding="utf-8")
            prompt = decider.compose_prompt(root=scratch, proposal_path=rel, repo="dolios")
        entries.append({
            "id": f"proposal-decision-{path.stem}",
            "task_type": "proposal_decision",
            "source": rel,
            "prompt": prompt,
            "gold": {
                "decision": verdict,  # "approved" | "abandoned" | ...
                "reasoning": full,
            },
        })
    return entries


def _failure_signature(row: dict) -> str | None:
    """Thin shim over `watchdog.failure_signature` — importable only inside the
    coder service subtree, so route through its sys.path addition above."""
    import watchdog  # type: ignore
    return watchdog.failure_signature(row)


_TRIAGE_PROMPT = """You are triaging failures for the Dolios autonomous-coder loop. Each tick either succeeds, holds (not a failure), or fails with an error. Your job is to summarize the ROOT CAUSE of a failing tick in a single short phrase a human can skim.

Return a one-line label — lowercase, under 60 chars, no trailing period.

# Tick record (JSON)

{row_json}

# Output

Reply with EXACTLY one line of JSON, nothing else:

{{"label": "short lowercase root-cause phrase"}}
"""


def build_failure_triage_entries(rows: list[dict]) -> list[dict]:
    """One entry per DISTINCT failure signature — the watchdog's dedup key is
    stable across incidental churn (timestamps, counters) so this keeps the
    eval set small without losing distinct failure modes."""
    by_sig: dict[str, dict] = {}
    for row in rows:
        sig = _failure_signature(row)
        if not sig:
            continue
        by_sig.setdefault(sig, row)

    entries: list[dict] = []
    for sig, row in sorted(by_sig.items()):
        # Keep the serialized record short so the prompt stays sane.
        trimmed = {k: v for k, v in row.items() if k != "snapshot"}
        for k in ("dispatch_error", "error", "review_error",
                  "merge_error", "close_error"):
            if isinstance(trimmed.get(k), str) and len(trimmed[k]) > 1200:
                trimmed[k] = trimmed[k][:1200] + " ...[truncated]"
        entries.append({
            "id": f"failure-triage-{len(entries) + 1:02d}",
            "task_type": "failure_triage",
            "source": f".dolios/tick-log.jsonl @ {row.get('iso')}",
            "prompt": _TRIAGE_PROMPT.format(row_json=json.dumps(trimmed, indent=2)),
            "gold": {
                "signature": sig,
                # Everything before the first colon = the kind ("hold:",
                # "sync_error:", etc). The suffix is the normalised error text.
                "kind": sig.split(":", 1)[0],
            },
        })
    return entries


def _interleave_weighted(*weighted: tuple[list[dict], int]) -> list[dict]:
    """Round-robin through the provided lists with per-list stride weights.
    A list with weight k advances k entries per round — so the larger
    pr_review list (≈3× the others) stays balanced in a --limit N sample.
    Each entry appears exactly once; lists that run out drop from the mix."""
    bundles = [{"it": iter(lst), "w": w, "done": False}
               for (lst, w) in weighted]
    out: list[dict] = []
    while not all(b["done"] for b in bundles):
        for b in bundles:
            if b["done"]:
                continue
            for _ in range(b["w"]):
                try:
                    out.append(next(b["it"]))
                except StopIteration:
                    b["done"] = True
                    break
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="print the entry counts per task type and exit")
    ap.add_argument("--reuse", action="store_true",
                    help="start from the recorded entries already in eval_set.jsonl "
                         "instead of fetching them again")
    ap.add_argument("--out", default=str(OUT), help="output JSONL path")
    args = ap.parse_args(argv)

    import planted_cases
    if args.reuse:
        recorded = _tick_rows(OUT)
    else:
        rows = _tick_rows(TICK_LOG) if TICK_LOG.exists() else []
        recorded = [*build_pr_review_entries(rows), *build_proposal_decision_entries(),
                    *build_failure_triage_entries(rows)]
    final = planted_cases.finish(recorded)

    def of(task: str, *, planted: bool) -> list[dict]:
        return [e for e in final if e["task_type"] == task and ("twin" in e) == planted]

    # Alternate recorded and planted, so `--limit` gets both answers.
    pr_entries = _interleave_weighted((of("pr_review", planted=False), 2),
                                      (of("pr_review", planted=True), 1))
    prop_entries = _interleave_weighted((of("proposal_decision", planted=False), 1),
                                        (of("proposal_decision", planted=True), 1))
    triage_entries = of("failure_triage", planted=False)

    # Interleave so `bench.py --limit N` produces a mix across task types,
    # not just the first task type's entries. Longer lists are stepped faster
    # proportional to their length — so pr_entries (≈3× the others) advances
    # twice per round. Each entry still appears exactly once.
    all_entries = _interleave_weighted(
        (prop_entries, 1), (triage_entries, 1), (pr_entries, 2),
    )
    summary = {
        "pr_review": len(pr_entries),
        "pr_review_build_errors": sum(1 for e in pr_entries if "build_error" in e),
        "proposal_decision": len(prop_entries),
        "failure_triage": len(triage_entries),
        "planted": sum(1 for e in final if "twin" in e),
        "total": len(all_entries),
    }
    print(json.dumps(summary, indent=2))

    if args.dry_run:
        return 0

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for e in all_entries:
            fh.write(json.dumps(e) + "\n")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
