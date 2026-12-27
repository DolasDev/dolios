#!/usr/bin/env python3
"""Score a local-model bench run against the eval set's gold answers.

Chunk 1 captured the physical throughput numbers (latency, tokens/s, errors,
availability). This module answers the different question chunk 2 cares about:
*when the local model returned a usable answer, did it agree with Claude?*

Agreement is defined per `task_type`:

  * ``pr_review``          — parse the trailing ``{"decision": ..., ...}`` JSON
                              from the response; compare the verdict (stem-
                              normalised, so "approve"/"approved" are one) to
                              the gold ``decision``.
  * ``proposal_decision``  — same JSON-tail extraction as pr_review. The
                              decider prompts for ``approve``/``abandon``; the
                              historical gold holds ``approved``/``abandoned``,
                              so stem-normalisation unifies them.
  * ``failure_triage``     — parse ``{"label": "..."}`` from the response and
                              test whether the label shares at least one
                              significant keyword with the gold signature.
                              The gold ``kind`` ("execute", "hold", "audit",
                              "sync_error", "merge_error") is one acceptable
                              keyword; we also mine the signature text for
                              salient tokens. This is looser than exact-match
                              because the triage prompt asks for a free-text
                              label, not a classification.

Entries without a parseable answer count as *disagreement*, not as missing —
the proposal's success threshold is about end-to-end task completion, and a
model that returns prose instead of JSON is not doing the job.

Output shape::

    {
      "model": "...",                      # copied from results file
      "ran_at": "...Z",
      "num_entries": 44,
      "overall": {"agree": 30, "n": 44, "pct": 68.18},
      "by_task_type": {
        "pr_review": {"agree": ..., "n": ..., "pct": ...,
                       "parse_failures": ...},
        ...
      },
      "trivial_baseline": {"overall": ..., "by_task_type": ...},
      "entries": [
        {"id": ..., "task_type": ..., "agree": true|false,
         "reason": "parsed decision=approve matches gold",
         "model_answer": {...}, "gold": {...}}
      ]
    }

CLI
---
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
# failure_triage keyword matching
# --------------------------------------------------------------------------- #
# Small stopword list — common English + benign words that leak into every
# signature. Short enough to review by eye; failure signatures are narrow
# enough that the surviving words are almost always meaningful.
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "when",
    "command", "returned", "status", "error", "non", "zero", "exit",
    "code", "line", "file", "path", "pull", "request",
    "none", "null", "true", "false",
    "unknown", "generic", "not", "but", "was", "has", "have", "had",
    "within", "checked", "check", "list", "map",
    "proposals", "dolios", "services", "coder", "src",
})
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def _signature_keywords(signature: str, kind: str) -> set[str]:
    """Salient words from a failure signature.

    `kind` (e.g. "execute", "hold", "merge_error") is always kept. Other
    tokens are kept if they're ≥ 3 chars and not in the small stopword list
    above. Numbers and hex blobs are dropped (regex anchors on a leading
    letter).

    Underscore-separated kinds like `merge_error` also contribute their
    stems (`merge`, `error`). This is intentional: the watchdog label is a
    machine-readable identifier, while a model's free-text label will spell
    the same concept as prose ("pr merge blocked" vs. the gold's literal
    `merge_error`). Stopwords still filter the parts, so `sync_error` →
    `{sync_error, sync}` (because `error` is a stopword) and the match
    stays about the salient half, not the generic one."""
    toks = {m.group(0).lower() for m in _WORD_RE.finditer(signature or "")}
    if kind:
        toks.add(kind.lower())
    expanded: set[str] = set()
    for t in toks:
        expanded.add(t)
        if "_" in t:
            expanded.update(p for p in t.split("_") if len(p) >= 3)
    return {t for t in expanded if t not in _STOPWORDS}


def _label_matches_signature(label: str, keywords: set[str]) -> tuple[bool, list[str]]:
    """Return `(agreed, matched_keywords)`. Label is lowercased before matching
    and we test for whole-word hits only (so "git" doesn't match "digit")."""
    if not label:
        return False, []
    label_words = {m.group(0).lower() for m in _WORD_RE.finditer(label)}
    hits = sorted(label_words & keywords)
    return bool(hits), hits


# --------------------------------------------------------------------------- #
# Per-entry scoring
# --------------------------------------------------------------------------- #
def score_pr_review(response: str, gold: dict) -> dict:
    parsed = _extract_trailing_json(response, required_key="decision")
    if parsed is None:
        return {"agree": False, "reason": "no decision JSON in response",
                "model_answer": None}
    model_v = _normalize_verdict(parsed.get("decision"))
    gold_v = _normalize_verdict(gold.get("decision"))
    agree = bool(model_v) and model_v == gold_v
    return {
        "agree": agree,
        "reason": f"model={model_v!r} gold={gold_v!r}",
        "model_answer": {"decision": model_v,
                          "reasoning": (parsed.get("reasoning") or "")[:400]},
    }


def score_proposal_decision(response: str, gold: dict) -> dict:
    # Same JSON tail shape as pr_review, different allowed verbs. Reuse the
    # extractor and only diverge on the normalisation contract.
    parsed = _extract_trailing_json(response, required_key="decision")
    if parsed is None:
        return {"agree": False, "reason": "no decision JSON in response",
                "model_answer": None}
    model_v = _normalize_verdict(parsed.get("decision"))
    gold_v = _normalize_verdict(gold.get("decision"))
    agree = bool(model_v) and model_v == gold_v
    return {
        "agree": agree,
        "reason": f"model={model_v!r} gold={gold_v!r}",
        "model_answer": {"decision": model_v,
                          "reasoning": (parsed.get("reasoning") or "")[:400]},
    }


def score_failure_triage(response: str, gold: dict) -> dict:
    parsed = _extract_trailing_json(response, required_key="label")
    label = (parsed or {}).get("label") if parsed else None
    if not label:
        # Fall back to using the whole response as the label — a few model
        # replies miss the JSON wrapper but still name the root cause. Being
        # lenient here reflects what a human triage-glance would accept.
        label = response or ""
    keywords = _signature_keywords(gold.get("signature", ""), gold.get("kind", ""))
    agreed, hits = _label_matches_signature(label, keywords)
    return {
        "agree": agreed,
        "reason": ("keyword hit: " + ", ".join(hits)) if agreed
                  else f"no keyword overlap with {sorted(keywords)!r}",
        "model_answer": {"label": label[:200] if isinstance(label, str) else None},
    }


SCORERS = {
    "pr_review": score_pr_review,
    "proposal_decision": score_proposal_decision,
    "failure_triage": score_failure_triage,
}


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #
def _trivial_response(entry: dict) -> str:
    if entry["task_type"] == "failure_triage":
        return json.dumps({"label": entry.get("prompt", "")})
    return '{"decision": "approve"}'


def score(results: dict, eval_set: list[dict]) -> dict:
    """Join results.entries to eval_set on `id`, score each, aggregate.

    `trivial_baseline` is what the same entries score for a "model" that
    approves everything and answers triage by repeating the prompt. Agreement
    only means something to the extent that it beats that."""
    out = _score(results, eval_set)
    by_id = {e["id"]: e for e in eval_set}
    trivial = [{"id": r["id"], "task_type": r["task_type"], "ok": True,
                "response": _trivial_response(by_id[r["id"]])}
               for r in results.get("entries", [])
               if r.get("id") in by_id and r.get("task_type") in SCORERS]
    base = _score({"entries": trivial}, eval_set)
    entries = out.pop("entries")
    out["trivial_baseline"] = {k: base[k] for k in ("overall", "by_task_type")}
    out["entries"] = entries
    return out


def _score(results: dict, eval_set: list[dict]) -> dict:
    gold_by_id = {e["id"]: e for e in eval_set}
    scored: list[dict] = []
    for rec in results.get("entries", []):
        rec_id = rec.get("id")
        tt = rec.get("task_type")
        gold_entry = gold_by_id.get(rec_id, {})
        gold = gold_entry.get("gold") or {}
        scorer = SCORERS.get(tt)
        if scorer is None:
            scored.append({"id": rec_id, "task_type": tt, "agree": False,
                           "reason": f"no scorer for task_type {tt!r}",
                           "model_answer": None, "gold": gold,
                           "model_ok": bool(rec.get("ok"))})
            continue
        if not rec.get("ok"):
            scored.append({"id": rec_id, "task_type": tt, "agree": False,
                           "reason": f"model error: {rec.get('error')}",
                           "model_answer": None, "gold": gold,
                           "model_ok": False})
            continue
        s = scorer(rec.get("response") or "", gold)
        s.update({"id": rec_id, "task_type": tt, "gold": gold,
                  "model_ok": True})
        scored.append(s)

    by_tt: dict[str, dict[str, Any]] = {}
    for tt in sorted({s["task_type"] for s in scored if s.get("task_type")}):
        rows = [s for s in scored if s["task_type"] == tt]
        agree = sum(1 for s in rows if s["agree"])
        parse_fail = sum(1 for s in rows
                         if s.get("model_ok") and s.get("model_answer") is None)
        by_tt[tt] = {
            "n": len(rows),
            "agree": agree,
            "pct": round(100.0 * agree / len(rows), 2) if rows else 0.0,
            "parse_failures": parse_fail,
        }

    agree_total = sum(1 for s in scored if s["agree"])
    return {
        "model": results.get("model"),
        "ran_at": results.get("ran_at"),
        "results_file_availability_pct": results.get("availability_pct"),
        "num_entries": len(scored),
        "overall": {
            "agree": agree_total,
            "n": len(scored),
            "pct": round(100.0 * agree_total / len(scored), 2) if scored else 0.0,
        },
        "by_task_type": by_tt,
        "entries": scored,
    }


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
