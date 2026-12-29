#!/usr/bin/env python3
"""Tests for the shadow-mode failure_triage path (ADR 0001).

No network: the HTTP client is injected, so CI never touches `dolo-llm`. The
tests cover the config loader, the per-row LLM call, and the top-level driver,
including the mode=off / mode=on refusals pinned by the ADR.
"""

from __future__ import annotations

import json
from pathlib import Path

import bench as b
import shadow_triage as st
from test_bench import FakeHTTP


# --------------------------------------------------------------------------- #
# load_config
# --------------------------------------------------------------------------- #
def test_load_config_returns_block(tmp_path: Path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "unrelated: 1\n"
        "local_model_shadow:\n"
        "  role: failure_triage\n"
        "  mode: shadow\n"
        "  model: qwen3:14b\n"
        "  base_url: http://dolo-llm:11434/\n"
        "  timeout_s: 90\n"
    )
    out = st.load_config(cfg)
    assert out is not None
    assert out.mode == "shadow"
    assert out.model == "qwen3:14b"
    assert out.base_url == "http://dolo-llm:11434"  # trailing slash stripped
    assert out.timeout_s == 90
    assert out.role == "failure_triage"


def test_load_config_missing_block_returns_none(tmp_path: Path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("unrelated: 1\n")
    assert st.load_config(cfg) is None


def test_load_config_missing_file_returns_none(tmp_path: Path):
    assert st.load_config(tmp_path / "nope.yaml") is None


# --------------------------------------------------------------------------- #
# failing_rows
# --------------------------------------------------------------------------- #
def test_failing_rows_skips_healthy_and_neutral_holds():
    rows = [
        {"kind": "audit", "audit_rc": 0, "ts": 100},               # healthy
        {"kind": "hold", "gate_reason": "pace target 50%", "ts": 101},  # neutral
        {"kind": "error", "error": "boom", "ts": 102},             # failure
        {"kind": "audit", "audit_rc": 2, "error": "ouch", "ts": 103},  # failure
    ]
    out = st.failing_rows(rows)
    assert [r["ts"] for r in out] == [102, 103]


def test_failing_rows_respects_since_ts():
    rows = [
        {"kind": "error", "error": "old",   "ts": 100},
        {"kind": "error", "error": "fresh", "ts": 500},
    ]
    out = st.failing_rows(rows, since_ts=200)
    assert [r["error"] for r in out] == ["fresh"]


# --------------------------------------------------------------------------- #
# triage_one
# --------------------------------------------------------------------------- #
def _config(**kw) -> st.ShadowConfig:
    defaults = dict(mode="shadow", model="qwen3:14b",
                    base_url="http://dolo-llm:11434",
                    timeout_s=30, role="failure_triage")
    defaults.update(kw)
    return st.ShadowConfig(**defaults)


def test_triage_one_returns_first_line_clipped_to_60_chars():
    long = "x" * 200
    http = FakeHTTP({"/api/generate": {"response": long + "\nextra"}})
    t = [0.0]

    def clock() -> float:
        t[0] += 1.5
        return t[0]

    out = st.triage_one({"kind": "error", "error": "e"}, _config(),
                        http_client=http, clock=clock)
    assert out["label"] == "x" * 60
    assert out["error"] is None
    assert out["latency_s"] == 1.5


def test_triage_one_records_timeout_without_raising():
    http = FakeHTTP({"/api/generate": b.HTTPError("timeout")})
    out = st.triage_one({"kind": "error", "error": "e"}, _config(),
                        http_client=http, clock=lambda: 0.0)
    assert out["label"] is None
    assert out["error"] == "timeout"


def test_triage_one_records_network_error_without_raising():
    http = FakeHTTP({"/api/generate": b.HTTPError("network error: refused")})
    out = st.triage_one({"kind": "error", "error": "e"}, _config(),
                        http_client=http, clock=lambda: 0.0)
    assert out["label"] is None
    assert "network error" in out["error"]


def test_triage_one_handles_empty_response():
    http = FakeHTTP({"/api/generate": {"response": "   "}})
    out = st.triage_one({"kind": "error", "error": "e"}, _config(),
                        http_client=http, clock=lambda: 0.0)
    assert out["label"] is None
    assert out["error"] == "empty response"


# --------------------------------------------------------------------------- #
# run — top-level driver, mode handling
# --------------------------------------------------------------------------- #
def test_run_off_mode_is_noop(tmp_path: Path):
    out_path = tmp_path / "shadow.jsonl"
    result = st.run(config=_config(mode="off"), rows=[{"kind": "error", "error": "x"}],
                    out_path=out_path)
    assert result == {"mode": "off", "ran": 0, "records": []}
    assert not out_path.exists()


def test_run_refuses_on_mode(tmp_path: Path):
    out_path = tmp_path / "shadow.jsonl"
    result = st.run(config=_config(mode="on"), rows=[{"kind": "error", "error": "x"}],
                    out_path=out_path)
    assert result["mode"] == "on-refused"
    assert "ADR 0002" in result["error"]
    assert not out_path.exists()


def test_run_none_config_is_noop(tmp_path: Path):
    out_path = tmp_path / "shadow.jsonl"
    result = st.run(config=None, rows=[{"kind": "error", "error": "x"}],
                    out_path=out_path)
    assert result == {"mode": "off", "ran": 0, "records": []}
    assert not out_path.exists()


def test_run_shadow_writes_one_record_per_failing_row(tmp_path: Path):
    out_path = tmp_path / "shadow.jsonl"
    rows = [
        {"kind": "error", "error": "boom", "iso": "2026-12-29T00:00:00Z", "ts": 1},
        {"kind": "audit", "audit_rc": 2, "error": "ouch\nmore",
         "iso": "2026-12-29T00:01:00Z", "ts": 2},
    ]
    labels = iter(["network hiccup: connection refused", "disk out of space"])
    http = FakeHTTP({"/api/generate": lambda body: {"response": next(labels)}})

    result = st.run(config=_config(mode="shadow"), rows=rows,
                    http_client=http, clock=lambda: 0.0,
                    out_path=out_path, now_iso="2026-12-29T12:00:00Z")

    assert result["mode"] == "shadow"
    assert result["ran"] == 2
    lines = out_path.read_text().splitlines()
    assert len(lines) == 2
    rec0 = json.loads(lines[0])
    assert rec0["llm_label"] == "network hiccup: connection refused"
    assert rec0["tick_iso"] == "2026-12-29T00:00:00Z"
    assert rec0["model"] == "qwen3:14b"
    assert rec0["mode"] == "shadow"
    assert rec0["deterministic_signature"] is not None
    assert rec0["error"] is None


def test_run_shadow_keeps_going_when_one_call_errors(tmp_path: Path):
    out_path = tmp_path / "shadow.jsonl"
    rows = [
        {"kind": "error", "error": "a", "iso": "t1", "ts": 1},
        {"kind": "error", "error": "b", "iso": "t2", "ts": 2},
    ]
    seq = iter([b.HTTPError("timeout"), {"response": "ok label"}])

    def route(body):
        got = next(seq)
        return got

    http = FakeHTTP({"/api/generate": route})
    result = st.run(config=_config(mode="shadow"), rows=rows,
                    http_client=http, clock=lambda: 0.0, out_path=out_path)
    assert result["ran"] == 2
    recs = [json.loads(line) for line in out_path.read_text().splitlines()]
    assert recs[0]["llm_label"] is None
    assert recs[0]["error"] == "timeout"
    assert recs[1]["llm_label"] == "ok label"
    assert recs[1]["error"] is None


def test_run_invalid_mode_is_refused(tmp_path: Path):
    result = st.run(config=_config(mode="bogus"), rows=[],
                    out_path=tmp_path / "x.jsonl")
    assert result["mode"] == "invalid"
    assert "unknown mode" in result["error"]


# --------------------------------------------------------------------------- #
# ADR 0001 pins: the config shipped in the repo must be shadow, not off/on.
# --------------------------------------------------------------------------- #
def test_shipped_config_defaults_to_shadow_mode():
    """The autonomous-coder config.yaml in this repo is the source of truth
    for the default. ADR 0001 pins it at `shadow`."""
    cfg = st.load_config(st.DEFAULT_CONFIG_PATH)
    assert cfg is not None, "shadow_triage block missing from shipped config"
    assert cfg.mode == "shadow"
    assert cfg.model == "qwen3:14b"
    assert cfg.role == "failure_triage"


if __name__ == "__main__":
    import sys

    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
