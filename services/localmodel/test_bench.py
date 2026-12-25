#!/usr/bin/env python3
"""Tests for the local-model benchmark harness.

These exercise the latency/tokens-per-second math, error handling, and
availability accounting against a fake HTTP client — no network, so CI can
run them without `dolo-llm` reachable.

Run under pytest or standalone: `python3 services/localmodel/test_bench.py`.
"""

from __future__ import annotations

import json

import bench as b


# --------------------------------------------------------------------------- #
# Fake HTTP client — url + body → canned response (or raises HTTPError)
# --------------------------------------------------------------------------- #
class FakeHTTP:
    """Replays canned responses keyed by URL substring.

    Each entry in `routes` is `substring -> callable(body) -> dict | Exception`.
    Non-callables are returned directly. Any unmatched URL raises HTTPError so
    tests don't silently pass a hole in the routing.
    """

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[tuple[str, dict | None]] = []

    def __call__(self, url: str, body: dict | None, timeout_s: int) -> dict:
        self.calls.append((url, body))
        for sub, resp in self.routes.items():
            if sub in url:
                if callable(resp):
                    out = resp(body)
                else:
                    out = resp
                if isinstance(out, Exception):
                    raise out
                return out
        raise b.HTTPError(f"no route for {url}")


# --------------------------------------------------------------------------- #
# check_availability
# --------------------------------------------------------------------------- #
def test_availability_ok_when_model_in_tags():
    http = FakeHTTP({"/api/tags": {"models": [{"name": "qwen3.6:35b-a3b"}]}})
    out = b.check_availability("http://x", "qwen3.6:35b-a3b", http_client=http)
    assert out["ok"] is True


def test_availability_fails_when_model_missing():
    http = FakeHTTP({"/api/tags": {"models": [{"name": "other:7b"}]}})
    out = b.check_availability("http://x", "qwen3.6:35b-a3b", http_client=http)
    assert out["ok"] is False
    assert "not in tags" in out["reason"]


def test_availability_fails_when_server_unreachable():
    http = FakeHTTP({"/api/tags": b.HTTPError("network error: Connection refused")})
    out = b.check_availability("http://x", "m", http_client=http)
    assert out["ok"] is False
    assert "unreachable" in out["reason"]


# --------------------------------------------------------------------------- #
# run_entry — latency, tokens/s, error paths
# --------------------------------------------------------------------------- #
def _entry(**kw):
    return {"id": "e1", "task_type": "pr_review", "prompt": "please review", **kw}


def test_run_entry_computes_tokens_per_second_from_ollama_timings():
    """Ollama returns eval_count + eval_duration (ns) — the harness must prefer
    those over wall-clock latency because they exclude load/queue time."""
    def gen(body):
        assert body["stream"] is False
        return {
            "response": "approve",
            "eval_count": 200,
            "eval_duration": 10_000_000_000,  # 10 s in ns → 20 tok/s
            "prompt_eval_count": 1500,
        }
    http = FakeHTTP({"/api/generate": gen})
    # Monotonic clock advances by 15s wall-clock (includes load time Ollama hides)
    ticks = iter([0.0, 15.0])
    rec = b.run_entry(_entry(), base_url="http://x", model="m",
                      timeout_s=60, http_client=http, clock=lambda: next(ticks))
    assert rec["ok"] is True
    assert rec["latency_s"] == 15.0
    # tokens/s is model-time (20), NOT wall-clock (200/15 ≈ 13.3).
    assert rec["tokens_per_second"] == 20.0
    assert rec["eval_tokens"] == 200
    assert rec["prompt_tokens"] == 1500


def test_run_entry_falls_back_to_wall_clock_when_no_eval_duration():
    """Older Ollama / some models don't surface `eval_duration`. The harness
    must still report tokens/s, using wall-clock as the denominator."""
    def gen(body):
        return {"response": "ok", "eval_count": 100}  # no eval_duration
    http = FakeHTTP({"/api/generate": gen})
    ticks = iter([0.0, 5.0])
    rec = b.run_entry(_entry(), base_url="http://x", model="m",
                      timeout_s=60, http_client=http, clock=lambda: next(ticks))
    assert rec["ok"] is True
    assert rec["tokens_per_second"] == 20.0  # 100 / 5s


def test_run_entry_marks_timeout_as_error_not_crash():
    """A timeout from the HTTP client must be captured as an error record, not
    propagated. The whole run must survive a single hang."""
    http = FakeHTTP({"/api/generate": b.HTTPError("timeout")})
    ticks = iter([0.0, 180.0])
    rec = b.run_entry(_entry(), base_url="http://x", model="m",
                      timeout_s=180, http_client=http, clock=lambda: next(ticks))
    assert rec["ok"] is False
    assert rec["error"] == "timeout"
    assert rec["latency_s"] == 180.0


def test_run_entry_marks_http_500_as_error_not_crash():
    http = FakeHTTP({"/api/generate": b.HTTPError("HTTP 500: internal")})
    ticks = iter([0.0, 2.0])
    rec = b.run_entry(_entry(), base_url="http://x", model="m",
                      timeout_s=60, http_client=http, clock=lambda: next(ticks))
    assert rec["ok"] is False
    assert rec["error"].startswith("HTTP 500")


def test_run_entry_marks_empty_response_as_error():
    """A 200 with an empty body isn't a win — the model served nothing."""
    http = FakeHTTP({"/api/generate": {"response": "", "eval_count": 0}})
    ticks = iter([0.0, 1.0])
    rec = b.run_entry(_entry(), base_url="http://x", model="m",
                      timeout_s=60, http_client=http, clock=lambda: next(ticks))
    assert rec["ok"] is False
    assert rec["error"] == "empty response"


def test_run_entry_response_tail_truncated():
    long = "X" * 5000
    http = FakeHTTP({"/api/generate":
                      {"response": long, "eval_count": 10, "eval_duration": 1_000_000_000}})
    ticks = iter([0.0, 1.0])
    rec = b.run_entry(_entry(), base_url="http://x", model="m",
                      timeout_s=60, http_client=http, clock=lambda: next(ticks))
    assert rec["ok"] is True
    assert len(rec["response_tail"]) == b.RESPONSE_TAIL_CHARS
    # Offline agreement scoring needs the whole answer, not just the tail.
    assert rec["response"] == long


# --------------------------------------------------------------------------- #
# run_bench — end-to-end with mixed success/failure
# --------------------------------------------------------------------------- #
def test_run_bench_preflight_fail_returns_zero_availability():
    """Model missing in /api/tags → 0% availability, no entries executed."""
    http = FakeHTTP({
        "/api/tags": {"models": [{"name": "other"}]},
        "/api/version": {"version": "0.9"},
    })
    result = b.run_bench(
        eval_set=[_entry(), _entry(id="e2")],
        base_url="http://x", model="m", timeout_s=60, http_client=http,
    )
    assert result["availability_pct"] == 0.0
    assert "preflight_error" in result
    assert result["entries"] == []


def test_run_bench_mixed_results_report_correct_availability():
    calls = {"n": 0}

    def gen(body):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"response": "ok1", "eval_count": 50,
                    "eval_duration": 5_000_000_000}
        if calls["n"] == 2:
            return b.HTTPError("timeout")
        return {"response": "ok3", "eval_count": 30,
                "eval_duration": 3_000_000_000}

    http = FakeHTTP({
        "/api/tags": {"models": [{"name": "m"}]},
        "/api/version": {"version": "0.9"},
        "/api/generate": gen,
    })
    ticks = iter([0.0, 5.0,    # entry 1 start/end
                  5.0, 185.0,  # entry 2 (timeout)
                  185.0, 188.0])  # entry 3
    result = b.run_bench(
        eval_set=[_entry(id="a"), _entry(id="b"), _entry(id="c")],
        base_url="http://x", model="m", timeout_s=180, http_client=http,
        clock=lambda: next(ticks),
    )
    # 2 of 3 OK → 66.67% availability.
    assert result["availability_pct"] == round(2 / 3 * 100, 2)
    assert result["summary"]["errors"]["count"] == 1
    assert result["summary"]["errors"]["kinds"]["timeout"] == 1
    assert result["num_entries"] == 3
    # tokens/s summary covers only the successful entries.
    assert result["summary"]["tokens_per_second"]["n"] == 2


def test_run_bench_summary_splits_by_task_type():
    """by_task_type separates PR review from proposal decision so the chunk 2
    comparison can look at them independently."""
    http = FakeHTTP({
        "/api/tags": {"models": [{"name": "m"}]},
        "/api/version": {"version": "0.9"},
        "/api/generate": {"response": "x", "eval_count": 100,
                           "eval_duration": 10_000_000_000},  # 10 tok/s
    })
    eval_set = [
        _entry(id="pr1", task_type="pr_review"),
        _entry(id="pr2", task_type="pr_review"),
        _entry(id="pp1", task_type="proposal_decision"),
    ]
    ticks = iter([0.0, 10.0, 10.0, 20.0, 20.0, 30.0])
    result = b.run_bench(eval_set=eval_set, base_url="http://x", model="m",
                         timeout_s=60, http_client=http,
                         clock=lambda: next(ticks))
    by = result["summary"]["by_task_type"]
    assert set(by.keys()) == {"pr_review", "proposal_decision"}
    assert by["pr_review"]["n"] == 2
    assert by["pr_review"]["ok"] == 2
    assert by["proposal_decision"]["n"] == 1
    assert by["pr_review"]["tokens_per_second"]["p50"] == 10.0


def test_run_entry_handles_entry_without_prompt():
    """eval-set entries can lack `prompt` (build-time gh failure). The harness
    must record the problem rather than send `None` to Ollama."""
    http = FakeHTTP({})  # /api/generate deliberately NOT routed — must not be called
    rec = b.run_entry({"id": "broken", "task_type": "pr_review",
                       "build_error": "gh failed"},
                      base_url="http://x", model="m", timeout_s=60,
                      http_client=http)
    assert rec["ok"] is False
    assert "no prompt" in rec["error"]
    assert http.calls == []


# --------------------------------------------------------------------------- #
# summary math
# --------------------------------------------------------------------------- #
def test_pcts_handles_empty_input():
    s = b._pcts([])
    assert s["n"] == 0
    assert s["p50"] is None


def test_pcts_percentiles():
    s = b._pcts([1.0, 2.0, 3.0, 4.0, 10.0])
    # Nearest-rank: p50 = rank(2) = 3.0; p90 = rank(4) = 10.0
    assert s["p50"] == 3.0
    assert s["p90"] == 10.0
    assert s["max"] == 10.0
    assert s["n"] == 5


# --------------------------------------------------------------------------- #
# load_eval_set — skip blank lines, parse JSONL
# --------------------------------------------------------------------------- #
def test_load_eval_set_skips_blank_lines(tmp_path):
    p = tmp_path / "e.jsonl"
    p.write_text(
        json.dumps({"id": "a", "prompt": "x"}) + "\n"
        + "\n"
        + json.dumps({"id": "b", "prompt": "y"}) + "\n",
        encoding="utf-8",
    )
    rows = b.load_eval_set(p)
    assert [r["id"] for r in rows] == ["a", "b"]


# --------------------------------------------------------------------------- #
# Pytest bootstrap — allow `python3 test_bench.py`
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import sys

    import pytest
    sys.exit(pytest.main([__file__, "-q", "-rN"]))
