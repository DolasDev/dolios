#!/usr/bin/env python3
"""Benchmark harness for the local model on `dolo-llm`.

Runs a fixed eval set (see `docs/experiments/local-model/eval_set.jsonl`)
against any Ollama model over its HTTP API and records the four metrics the
proposal commits to measuring in chunk 1:

  * latency        — wall-clock seconds per entry
  * tokens/s       — eval tokens divided by eval duration (Ollama returns both)
  * errors         — per-entry error string if the call failed / timed out
  * availability_pct — share of entries that returned a non-empty response

These are physical throughput numbers, not agreement. Shadow-mode agreement vs
Claude's historical decisions is a chunk 2 concern — on purpose, so this chunk
lands even if the eval set still needs curation.

  Design notes
  ------------
- Runs entries sequentially. The RTX 3060 serves one model at a time (see
  `MODEL_OPTIONS.md` → "GPU is single-tenant") and sharing with the hermes
  chat agent is already tight; parallel calls would only trade latency for
  contention and slower hermes replies.
- Each call has a per-entry timeout. Timeout counts as an error, not a crash:
  the harness keeps going so one hang doesn't kill the whole run. That matches
  the proposal's mitigation ("skip the run if `dolo-llm` is unreachable
  instead of failing the tick").
- The HTTP client is injectable (`http_client` param). Tests use a fake, so
  CI never needs real network.

  Output shape (JSON)
  -------------------
    {
      "model": "qwen3.6:35b-a3b",
      "base_url": "http://dolo-llm:11434",
      "ollama_version": "0.x.y" | null,
      "ran_at": "2026-12-23T...Z",
      "timeout_s": 180,
      "num_entries": 44,
      "availability_pct": 93.18,
      "summary": {
        "latency_s": {"p50": 12.3, "p90": 42.1, "max": 61.0, "mean": 18.4},
        "tokens_per_second": {"p50": 11.8, "p90": 14.2, "mean": 12.0},
        "errors": {"count": 3, "kinds": {"timeout": 2, "http_500": 1}},
        "by_task_type": {"pr_review": {...}, ...}
      },
      "entries": [
        {"id": "...", "task_type": "...", "latency_s": 12.3,
         "tokens_per_second": 11.8, "eval_tokens": 145, "prompt_tokens": 2018,
         "response": "...", "response_tail": "...}", "ok": true, "error": null}
      ]
    }

  CLI
  ---
    python3 services/localmodel/bench.py \\
        --eval-set docs/experiments/local-model/eval_set.jsonl \\
        --model qwen3.6:35b-a3b \\
        --out docs/experiments/local-model/results-qwen3.6-35b-a3b-$(date +%F).json

    --limit N              run only the first N entries (smoke test)
    --timeout-s N          per-call timeout in seconds (default 180)
    --base-url URL         override http://dolo-llm:11434

  Exit codes
  ----------
    0  — ran to completion (results written; may still contain errors)
    2  — pre-flight failure: Ollama unreachable OR model not loaded
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "http://dolo-llm:11434"
DEFAULT_TIMEOUT_S = 180
MAX_NETWORK_ERRORS = 3
# Short tail for skimming in `git diff`; the full `response` sits next to it
# because agreement is scored offline from the results file.
RESPONSE_TAIL_CHARS = 400


# --------------------------------------------------------------------------- #
# HTTP client — thin wrapper over urllib, injectable for tests
# --------------------------------------------------------------------------- #
class HTTPError(RuntimeError):
    """One of: network unreachable, non-2xx, or malformed JSON response."""


HttpClient = Callable[[str, dict | None, int], dict]


def real_http_client(url: str, body: dict | None, timeout_s: int) -> dict:
    """POST (body != None) or GET (body is None), return parsed JSON."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data,
                                  method="POST" if body is not None else "GET")
    if body is not None:
        req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise HTTPError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise HTTPError(f"network error: {exc.reason}") from exc
    except TimeoutError as exc:
        raise HTTPError("timeout") from exc
    except OSError as exc:  # connection dropped mid-response
        raise HTTPError(f"network error: {exc}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPError(f"invalid JSON response: {raw[:200]}") from exc


# --------------------------------------------------------------------------- #
# Ollama probes
# --------------------------------------------------------------------------- #
def check_availability(base_url: str, model: str, *,
                       http_client: HttpClient = real_http_client,
                       timeout_s: int = 10) -> dict:
    """Pre-flight: is the server up, and does it have `model`?

    `/api/tags` is cheap (just lists local models), so we use it twice as a
    liveness + model-presence probe before the real eval starts. Returns a
    structured result either way — the caller decides whether to fail or carry
    on with a "model not loaded" result record."""
    try:
        tags = http_client(f"{base_url}/api/tags", None, timeout_s)
    except HTTPError as exc:
        return {"ok": False, "reason": f"tags endpoint unreachable: {exc}"}
    models = [m.get("name") for m in (tags.get("models") or [])]
    if model not in models:
        return {"ok": False, "reason": f"model {model!r} not in tags: {models[:5]}",
                "models": models}
    return {"ok": True, "models": models}


def ollama_version(base_url: str, *, http_client: HttpClient = real_http_client,
                   timeout_s: int = 5) -> str | None:
    """Best-effort — version is useful metadata, not a reason to fail the run."""
    try:
        v = http_client(f"{base_url}/api/version", None, timeout_s)
    except HTTPError:
        return None
    return v.get("version")


# --------------------------------------------------------------------------- #
# Per-entry call
# --------------------------------------------------------------------------- #
def run_entry(entry: dict, *, base_url: str, model: str, timeout_s: int,
              http_client: HttpClient = real_http_client,
              clock: Callable[[], float] = time.monotonic) -> dict:
    """Run one eval-set entry against Ollama's `/api/generate`.

    Ollama's generate endpoint returns `eval_count` (output tokens),
    `eval_duration` (ns), `prompt_eval_count`, and `response`. We compute
    tokens/s from `eval_count / (eval_duration/1e9)` when available; otherwise
    fall back to `eval_count / wall_clock_latency`. Streaming is disabled so
    the response arrives as a single JSON document."""
    prompt = entry.get("prompt")
    base_record: dict[str, Any] = {
        "id": entry.get("id"),
        "task_type": entry.get("task_type"),
        "ok": False,
        "latency_s": None,
        "tokens_per_second": None,
        "eval_tokens": None,
        "prompt_tokens": None,
        "response": None,
        "response_tail": None,
        "error": None,
    }
    if not prompt:
        base_record["error"] = "entry has no prompt (build error?)"
        return base_record

    body = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.2},  # bias deterministic, see MODEL_OPTIONS.md
    }
    t0 = clock()
    try:
        resp = http_client(f"{base_url}/api/generate", body, timeout_s)
    except HTTPError as exc:
        base_record["latency_s"] = round(clock() - t0, 3)
        msg = str(exc)
        base_record["error"] = "timeout" if msg == "timeout" else msg[:200]
        return base_record
    latency = clock() - t0

    eval_count = resp.get("eval_count")
    eval_duration_ns = resp.get("eval_duration")
    if eval_count and eval_duration_ns:
        tps = eval_count / (eval_duration_ns / 1e9)
    elif eval_count and latency > 0:
        tps = eval_count / latency
    else:
        tps = None

    response_text = resp.get("response") or ""
    base_record.update({
        "ok": bool(response_text),
        "latency_s": round(latency, 3),
        "tokens_per_second": round(tps, 2) if tps is not None else None,
        "eval_tokens": eval_count,
        "prompt_tokens": resp.get("prompt_eval_count"),
        "response": response_text or None,
        "response_tail": response_text[-RESPONSE_TAIL_CHARS:] if response_text else None,
    })
    if not response_text:
        base_record["error"] = "empty response"
    return base_record


# --------------------------------------------------------------------------- #
# Summary math
# --------------------------------------------------------------------------- #
def _pcts(values: list[float]) -> dict:
    """p50/p90/max/mean for a list of numbers. None if empty."""
    if not values:
        return {"p50": None, "p90": None, "max": None, "mean": None, "n": 0}
    s = sorted(values)
    # Linear interpolation isn't worth the complexity for n<100; nearest-rank
    # is standard for benchmark distributions.
    p50 = s[int(round(0.5 * (len(s) - 1)))]
    p90 = s[int(round(0.9 * (len(s) - 1)))]
    return {
        "p50": round(p50, 3),
        "p90": round(p90, 3),
        "max": round(max(s), 3),
        "mean": round(statistics.fmean(s), 3),
        "n": len(s),
    }


def summarize(records: list[dict]) -> dict:
    latencies = [r["latency_s"] for r in records if r["ok"] and r["latency_s"] is not None]
    tps = [r["tokens_per_second"] for r in records
           if r["ok"] and r["tokens_per_second"] is not None]
    errors = [r for r in records if r["error"]]
    error_kinds: dict[str, int] = {}
    for r in errors:
        # Collapse specific error strings to coarse buckets for the summary.
        msg = r["error"]
        if msg == "timeout":
            kind = "timeout"
        elif msg.startswith("HTTP "):
            kind = "http_" + msg.split(" ", 2)[1].rstrip(":")
        elif "network error" in msg:
            kind = "network"
        elif msg == "empty response":
            kind = "empty_response"
        else:
            kind = "other"
        error_kinds[kind] = error_kinds.get(kind, 0) + 1

    by_task: dict[str, dict] = {}
    task_types = sorted({r["task_type"] for r in records if r["task_type"]})
    for tt in task_types:
        rows = [r for r in records if r["task_type"] == tt]
        ok_rows = [r for r in rows if r["ok"]]
        by_task[tt] = {
            "n": len(rows),
            "ok": len(ok_rows),
            "latency_s": _pcts([r["latency_s"] for r in ok_rows
                                if r["latency_s"] is not None]),
            "tokens_per_second": _pcts([r["tokens_per_second"] for r in ok_rows
                                        if r["tokens_per_second"] is not None]),
        }

    return {
        "latency_s": _pcts(latencies),
        "tokens_per_second": _pcts(tps),
        "errors": {"count": len(errors), "kinds": error_kinds},
        "by_task_type": by_task,
    }


# --------------------------------------------------------------------------- #
# Eval-set loader + driver
# --------------------------------------------------------------------------- #
def load_eval_set(path: Path) -> list[dict]:
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def run_bench(*, eval_set: list[dict], base_url: str, model: str,
              timeout_s: int,
              http_client: HttpClient = real_http_client,
              clock: Callable[[], float] = time.monotonic,
              on_entry: Callable[[int, dict], None] | None = None,
              prior: dict[str, dict] | None = None,
              stop_when_unreachable: bool = False) -> dict:
    """Pre-flight the server, then run each entry. Returns the full result
    dict (metadata + summary + per-entry records). `on_entry(i, record)` is
    called after each entry so a CLI can print progress — tests leave it as
    None.

    `prior` maps entry id to a record from an interrupted run; those entries
    are reused, not re-run. With `stop_when_unreachable`, MAX_NETWORK_ERRORS
    network errors in a row raise HTTPError, and none of them is passed to
    `on_entry`: a dead server isn't a measurement of the model."""
    availability = check_availability(base_url, model, http_client=http_client)
    version = ollama_version(base_url, http_client=http_client)
    if not availability["ok"]:
        return {
            "model": model,
            "base_url": base_url,
            "ollama_version": version,
            "ran_at": _utc_now_iso(),
            "timeout_s": timeout_s,
            "num_entries": len(eval_set),
            "availability_pct": 0.0,
            "preflight_error": availability["reason"],
            "entries": [],
            "summary": summarize([]),
        }

    records: list[dict] = []
    unsure: list[tuple[int, dict]] = []  # network errors not yet reported

    def report() -> None:
        for item in unsure:
            if on_entry:
                on_entry(*item)
        unsure.clear()

    for i, entry in enumerate(eval_set):
        if prior and entry.get("id") in prior:
            records.append(prior[entry["id"]])
            continue
        rec = run_entry(entry, base_url=base_url, model=model,
                        timeout_s=timeout_s,
                        http_client=http_client, clock=clock)
        records.append(rec)
        unsure.append((i, rec))
        if stop_when_unreachable and "network error" in (rec["error"] or ""):
            if len(unsure) >= MAX_NETWORK_ERRORS:
                raise HTTPError(f"server unreachable: {rec['error']}")
            continue
        report()
    report()

    ok_count = sum(1 for r in records if r["ok"])
    availability_pct = round(100.0 * ok_count / len(records), 2) if records else 0.0
    return {
        "model": model,
        "base_url": base_url,
        "ollama_version": version,
        "ran_at": _utc_now_iso(),
        "timeout_s": timeout_s,
        "num_entries": len(records),
        "availability_pct": availability_pct,
        "summary": summarize(records),
        "entries": records,
    }


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Benchmark a local Ollama model "
                                             "against the eval set.")
    ap.add_argument("--eval-set", required=True,
                    help="path to eval_set.jsonl")
    ap.add_argument("--model", required=True,
                    help="Ollama model tag (e.g. qwen3.6:35b-a3b)")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL,
                    help=f"Ollama base URL (default {DEFAULT_BASE_URL})")
    ap.add_argument("--timeout-s", type=int, default=DEFAULT_TIMEOUT_S,
                    help=f"per-call timeout in seconds (default {DEFAULT_TIMEOUT_S})")
    ap.add_argument("--out", required=True,
                    help="results JSON output path")
    ap.add_argument("--limit", type=int, default=None,
                    help="only run the first N entries (smoke test)")
    args = ap.parse_args(argv)

    eval_set = load_eval_set(Path(args.eval_set))
    if args.limit is not None:
        eval_set = eval_set[:args.limit]

    def progress(i: int, rec: dict) -> None:
        tag = "ok" if rec["ok"] else f"ERR[{rec['error']}]"
        lat = rec["latency_s"]
        tps = rec["tokens_per_second"]
        print(f"[{i + 1}/{len(eval_set)}] {rec['id']}  {tag}  "
              f"latency={lat}s tps={tps}", file=sys.stderr)

    result = run_bench(
        eval_set=eval_set, base_url=args.base_url, model=args.model,
        timeout_s=args.timeout_s, on_entry=progress,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out_path}", file=sys.stderr)

    if "preflight_error" in result:
        print(f"preflight failed: {result['preflight_error']}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
