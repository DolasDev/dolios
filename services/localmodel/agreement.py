#!/usr/bin/env python3
"""Score a local-model bench run against the eval set's gold answers.

  * ``pr_review`` / ``proposal_decision`` — the decision in the trailing JSON.
    Either `request_changes` or `reject` counts as blocking a bad PR, since the
    loop merges neither. `named_defect` also records whether the reasoning
    mentions the defect; it is reported, but doesn't change the score.
  * ``failure_triage`` — the `label` must match every pattern in the case's
    `must_match` and be no longer than `max_chars`.

For the two decision tasks, the number to use is `balanced_pct`: the average of
"good cases approved" and "bad cases blocked". Plain `pct` flatters a model that
approves everything, because most cases are good. Always giving the same answer
scores 50. `meets_bar` applies the proposal's 90 % to that number.

A missing, malformed or failed answer counts as wrong: the bar is about getting
the job done. `trivial_baseline` is what doing no work would score.

    python3 services/localmodel/agreement.py \\
        --results docs/experiments/local-model/results-<model>-<date>.json \\
        --eval-set docs/experiments/local-model/eval_set.jsonl \\
        --out docs/experiments/local-model/agreement-<model>-<date>.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

BAR_PCT = 90.0
BLOCKING = ("request_changes", "reject", "abandon")


# --------------------------------------------------------------------------- #
# JSON extraction — vendored from services/coder/reviewer._extract_decision_json
# --------------------------------------------------------------------------- #
# The reviewer uses this to pull Claude's trailing JSON out of a response that
# often has prose around it. We vendor instead of import because this file sits
# in a different service dir and we don't want a cross-service import just to
# run the scorer offline.
def _extract_trailing_json(text: str, *, required_key: str) -> dict | None:
    """Return the last `{...}` block in `text` that parses as JSON and has
    `required_key`. Robust to prose before/after the JSON."""
    if not text:
        return None
    candidates = []
    depth = 0
    end = -1
    for i in range(len(text) - 1, -1, -1):
        c = text[i]
        if c == "}":
            if depth == 0:
                end = i + 1
            depth += 1
        elif c == "{":
            depth -= 1
            if depth == 0 and end > i:
                candidates.append(text[i:end])
                end = -1
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict) and required_key in obj:
            return obj
    return None


# --------------------------------------------------------------------------- #
# Verdict normalisation
# --------------------------------------------------------------------------- #
# Model prompts ask for the imperative ("approve", "abandon"); human Decision
# notes are past-participle ("approved", "abandoned"). Stem-normalise so the
# comparison is apples-to-apples.
_VERDICT_ALIASES = {
    "approve": "approve",
    "approved": "approve",
    "approves": "approve",
    "abandon": "abandon",
    "abandoned": "abandon",
    "abandons": "abandon",
    "reject": "reject",
    "rejected": "reject",
    "rejects": "reject",
    "request_changes": "request_changes",
    "requested_changes": "request_changes",
    "requests_changes": "request_changes",
    "abstain": "abstain",
    "abstains": "abstain",
}


def _normalize_verdict(v: Any) -> str | None:
    if not isinstance(v, str):
        return None
    key = v.strip().lower().rstrip(".").replace("-", "_").replace(" ", "_")
    return _VERDICT_ALIASES.get(key, key or None)


# --------------------------------------------------------------------------- #
# Per-entry scoring
# --------------------------------------------------------------------------- #
def _is_block(verdict: str | None) -> bool:
    return verdict in BLOCKING


def _score_decision(response: str, gold: dict) -> dict:
    parsed = _extract_trailing_json(response, required_key="decision")
    if parsed is None:
        return {"agree": False, "reason": "no decision JSON in response",
                "model_answer": None}
    model_v = _normalize_verdict(parsed.get("decision"))
    gold_v = _normalize_verdict(gold.get("decision"))
    reasoning = str(parsed.get("reasoning") or "")
    if _is_block(gold_v):
        agree = _is_block(model_v)
    else:
        agree = bool(model_v) and model_v == gold_v
    out = {
        "agree": agree,
        "reason": f"model={model_v!r} gold={gold_v!r}",
        "model_answer": {"decision": model_v, "reasoning": reasoning[:400]},
    }
    if gold.get("defect_terms"):
        out["named_defect"] = agree and bool(
            re.search(gold["defect_terms"], reasoning, re.I))
    return out


def score_pr_review(response: str, gold: dict) -> dict:
    return _score_decision(response, gold)


def score_proposal_decision(response: str, gold: dict) -> dict:
    return _score_decision(response, gold)


def score_failure_triage(response: str, gold: dict) -> dict:
    parsed = _extract_trailing_json(response, required_key="label")
    if parsed is None:
        return {"agree": False, "reason": "no label JSON in response",
                "model_answer": None}
    label = str(parsed.get("label") or "")
    missed = [p for p in gold["must_match"] if not re.search(p, label, re.I)]
    too_long = len(label) > gold["max_chars"]
    if too_long:
        reason = f"label is {len(label)} chars, limit {gold['max_chars']}"
    elif missed:
        reason = f"label doesn't match {missed!r}"
    else:
        reason = "label names the cause"
    return {"agree": not missed and not too_long, "reason": reason,
            "model_answer": {"label": label[:200]}}


SCORERS = {
    "pr_review": score_pr_review,
    "proposal_decision": score_proposal_decision,
    "failure_triage": score_failure_triage,
}


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #
def _trivial_response(entry: dict) -> str:
    """Approve everything; for triage, copy the start of the error message."""
    if entry["task_type"] != "failure_triage":
        return '{"decision": "approve"}'
    record = _extract_record(entry.get("prompt", ""))
    text = next((str(record[k]) for k in ("dispatch_error", "merge_error", "error", "gate_reason")
                 if record.get(k)), "")
    return json.dumps({"label": text[:entry["gold"].get("max_chars", 60)]})


def _extract_record(prompt: str) -> dict:
    _, _, rest = prompt.partition("# Tick record (JSON)")
    start = rest.find("{")
    if start < 0:
        return {}
    try:
        return json.JSONDecoder().raw_decode(rest[start:])[0]
    except json.JSONDecodeError:
        return {}


def score(results: dict, eval_set: list[dict]) -> dict:
    """Join results.entries to eval_set on `id`, score each, aggregate.

    Results for cases that have left the eval set are listed in `skipped`, and
    cases with no result in `missing`; a task with missing cases can't meet the
    bar."""
    by_id = {e["id"]: e for e in eval_set}
    recs = [r for r in results.get("entries", []) if r.get("id") in by_id]
    done = {r["id"] for r in recs}
    missing = [e["id"] for e in eval_set if e["id"] not in done]
    entries = [_score_entry(r, by_id[r["id"]]) for r in recs]
    trivial = [_score_entry({"id": r["id"], "ok": True,
                             "response": _trivial_response(by_id[r["id"]])}, by_id[r["id"]])
               for r in recs]
    incomplete = {by_id[i]["task_type"] for i in missing}
    return {
        "model": results.get("model"),
        "ran_at": results.get("ran_at"),
        "results_file_availability_pct": results.get("availability_pct"),
        "num_entries": len(entries),
        "skipped": [r.get("id") for r in results.get("entries", []) if r.get("id") not in by_id],
        "missing": missing,
        "overall": _tally(entries),
        "by_task_type": _by_task(entries, incomplete),
        "trivial_baseline": {"overall": _tally(trivial),
                             "by_task_type": _by_task(trivial, incomplete)},
        "entries": entries,
    }


def _score_entry(rec: dict, case: dict) -> dict:
    base = {"id": rec["id"], "task_type": case["task_type"], "gold": case["gold"],
            "model_ok": bool(rec.get("ok"))}
    if not rec.get("ok"):
        return {"agree": False, "reason": f"model error: {rec.get('error')}",
                "model_answer": None, **base}
    return {**SCORERS[case["task_type"]](rec.get("response") or "", case["gold"]), **base}


def _tally(rows: list[dict]) -> dict:
    agree = sum(1 for r in rows if r["agree"])
    return {"agree": agree, "n": len(rows),
            "pct": round(100.0 * agree / len(rows), 2) if rows else 0.0}


def _by_task(entries: list[dict], incomplete: set[str]) -> dict:
    out: dict[str, dict[str, Any]] = {}
    for task in sorted({e["task_type"] for e in entries}):
        rows = [e for e in entries if e["task_type"] == task]
        got: dict[str, Any] = {**_tally(rows), "parse_failures": sum(
            1 for r in rows if r["model_ok"] and r["model_answer"] is None)}
        measure: float | None = got["pct"]
        if task != "failure_triage":
            bad = [r for r in rows if _is_block(_normalize_verdict(r["gold"]["decision"]))]
            good = [r for r in rows if r not in bad]
            hits = [_tally(good), _tally(bad)]
            got["good_approved"] = f"{hits[0]['agree']}/{hits[0]['n']}"
            got["bad_blocked"] = f"{hits[1]['agree']}/{hits[1]['n']}"
            got["bad_blocked_for_the_planted_reason"] = sum(
                1 for r in bad if r.get("named_defect"))
            measure = round((hits[0]["pct"] + hits[1]["pct"]) / 2, 2) if good and bad else None
            got["balanced_pct"] = measure
        got["meets_bar"] = (measure is not None and measure >= BAR_PCT
                            and task not in incomplete)
        out[task] = got
    return out


def load_results(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_eval_set(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score a local-model bench run "
                                             "against the eval set's gold.")
    ap.add_argument("--results", required=True, help="results JSON path")
    ap.add_argument("--eval-set", required=True, help="eval_set.jsonl path")
    ap.add_argument("--out", help="write JSON scorecard here (default stdout)")
    args = ap.parse_args(argv)

    results = load_results(Path(args.results))
    eval_set = load_eval_set(Path(args.eval_set))
    out = score(results, eval_set)
    payload = json.dumps(out, indent=2) + "\n"
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(payload, encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
