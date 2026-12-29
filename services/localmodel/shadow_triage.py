#!/usr/bin/env python3
"""Shadow-mode failure_triage via the local model (ADR 0001).

Reads the loop's tick log, picks rows that failed, and — when
`local_model_shadow.mode` in the autonomous-coder profile config is `shadow`
or `on` — asks the configured local model for a one-line root-cause label.
Writes one record per row to `.dolios/shadow-triage.jsonl` for later scoring
against the deterministic `watchdog.failure_signature`. No existing code path
is modified; nothing fails if `dolo-llm` is unreachable.

Promotion to `mode: on` is deliberately blocked here — ADR 0001 requires a
follow-up ADR against shadow data at n ≥ 30 before switching the daily
report over to LLM labels.

Usage
-----
    python3 services/localmodel/shadow_triage.py             # last 24h
    python3 services/localmodel/shadow_triage.py --hours 48  # wider window
    python3 services/localmodel/shadow_triage.py --dry-run   # print, don't call

Exit codes
----------
    0  — completed (even if some rows errored; errors are logged)
    0  — mode is `off` (no-op)
    2  — config refuses the requested mode (currently `on`)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOLIOS_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(DOLIOS_ROOT / "services" / "coder"))

import bench as b  # noqa: E402  — shares HTTP client + HTTPError
import watchdog as wd  # noqa: E402  — reuses failure_signature()

DEFAULT_CONFIG_PATH = DOLIOS_ROOT / "employees" / "autonomous-coder" / "config.yaml"
DEFAULT_LOG = DOLIOS_ROOT / ".dolios" / "tick-log.jsonl"
DEFAULT_OUT = DOLIOS_ROOT / ".dolios" / "shadow-triage.jsonl"
DEFAULT_WINDOW_HOURS = 24

# Keep labels short so the daily report line stays scannable. Matches the
# eval-set triage prompt's own 60-char cap.
LABEL_PROMPT = (
    "You are triaging failures for the Dolios autonomous-coder loop. Each "
    "tick either succeeds, holds (not a failure), or fails with an error. "
    "Your job is to summarize the ROOT CAUSE of a failing tick in a single "
    "short phrase a human can skim.\n\n"
    "Return a one-line label — lowercase, under 60 chars, no trailing "
    "period.\n\n"
    "# Tick record (JSON)\n\n"
)


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ShadowConfig:
    mode: str                 # "shadow" | "off" | "on"
    model: str
    base_url: str
    timeout_s: int
    role: str                 # expected to be "failure_triage"


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> ShadowConfig | None:
    """Return the `local_model_shadow:` block, or None if the file / block
    is missing (treated as mode: off upstream)."""
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("pyyaml is required to load shadow-triage config") from exc
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    raw = yaml.safe_load(text) or {}
    block = raw.get("local_model_shadow")
    if not block:
        return None
    return ShadowConfig(
        mode=str(block.get("mode", "off")).lower(),
        model=str(block.get("model", "")),
        base_url=str(block.get("base_url", "http://dolo-llm:11434")).rstrip("/"),
        timeout_s=int(block.get("timeout_s", 90)),
        role=str(block.get("role", "failure_triage")),
    )


# --------------------------------------------------------------------------- #
# Row selection
# --------------------------------------------------------------------------- #
def _read_tail(log_path: Path, n: int = 2000) -> list[dict]:
    if not log_path.exists():
        return []
    rows: list[dict] = []
    with log_path.open() as fh:
        for line in fh.readlines()[-n:]:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def failing_rows(rows: list[dict], *, since_ts: float | None = None) -> list[dict]:
    """Rows with a non-None failure_signature, optionally filtered by ts."""
    out: list[dict] = []
    for r in rows:
        sig = wd.failure_signature(r)
        if not sig:
            continue
        if since_ts is not None and float(r.get("ts", 0)) < since_ts:
            continue
        out.append(r)
    return out


# --------------------------------------------------------------------------- #
# LLM call
# --------------------------------------------------------------------------- #
def _row_prompt(row: dict) -> str:
    # One compact JSON doc. Tick rows are typically a few hundred bytes.
    return LABEL_PROMPT + json.dumps(row, indent=2, default=str)


def triage_one(row: dict, config: ShadowConfig, *,
               http_client: b.HttpClient = b.real_http_client,
               clock: Callable[[], float] = time.monotonic) -> dict:
    """Call the local model with a single failing row. Returns a record
    (never raises) with the label, latency, and any error string."""
    prompt = _row_prompt(row)
    body = {
        "model": config.model,
        "prompt": prompt,
        "stream": False,
        # Match bench.py — low temp for deterministic one-liners.
        "options": {"temperature": 0.2},
    }
    t0 = clock()
    try:
        resp = http_client(f"{config.base_url}/api/generate", body, config.timeout_s)
    except b.HTTPError as exc:
        return {
            "label": None,
            "latency_s": round(clock() - t0, 3),
            "error": "timeout" if str(exc) == "timeout" else str(exc)[:200],
        }
    latency = round(clock() - t0, 3)
    text = (resp.get("response") or "").strip()
    # Collapse to one line, clip to the prompt's own cap.
    label = text.splitlines()[0][:60] if text else None
    return {
        "label": label,
        "latency_s": latency,
        "error": None if label else "empty response",
    }


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_record(row: dict, config: ShadowConfig, triage: dict,
                 *, now_iso: str | None = None) -> dict:
    return {
        "ts": now_iso or _utc_now_iso(),
        "tick_iso": row.get("iso"),
        "tick_kind": row.get("kind"),
        "model": config.model,
        "mode": config.mode,
        "deterministic_signature": wd.failure_signature(row),
        "llm_label": triage["label"],
        "latency_s": triage["latency_s"],
        "error": triage["error"],
    }


def write_record(record: dict, out_path: Path = DEFAULT_OUT) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #
def run(*, config: ShadowConfig | None,
        rows: list[dict],
        http_client: b.HttpClient = b.real_http_client,
        clock: Callable[[], float] = time.monotonic,
        out_path: Path = DEFAULT_OUT,
        now_iso: str | None = None,
        write: bool = True) -> dict:
    """Iterate failing rows, shadow-triage each, collect results.

    Returns a summary dict — no exceptions on per-row failures, so one hang
    doesn't kill the whole pass. Mode == `on` is refused here because ADR
    0001 blocks promotion without ADR 0002."""
    if config is None or config.mode == "off":
        return {"mode": "off", "ran": 0, "records": []}
    if config.mode == "on":
        return {
            "mode": "on-refused",
            "ran": 0,
            "records": [],
            "error": ("mode=on is refused until ADR 0002 is written against "
                      "shadow data at n >= 30 (see docs/adr/0001-local-model-role.md)"),
        }
    if config.mode != "shadow":
        return {
            "mode": "invalid",
            "ran": 0,
            "records": [],
            "error": f"unknown mode: {config.mode!r} (expected shadow|off|on)",
        }

    records: list[dict] = []
    for row in rows:
        triage = triage_one(row, config, http_client=http_client, clock=clock)
        rec = build_record(row, config, triage, now_iso=now_iso)
        records.append(rec)
        if write:
            write_record(rec, out_path=out_path)
    return {"mode": "shadow", "ran": len(records), "records": records}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Shadow-mode failure_triage via the local model (ADR 0001)."
    )
    ap.add_argument("--config", default=str(DEFAULT_CONFIG_PATH),
                    help="autonomous-coder profile config.yaml")
    ap.add_argument("--log", default=str(DEFAULT_LOG),
                    help="tick log to triage from")
    ap.add_argument("--out", default=str(DEFAULT_OUT),
                    help="shadow-triage JSONL output (append)")
    ap.add_argument("--hours", type=int, default=DEFAULT_WINDOW_HOURS,
                    help=f"window of tick-log rows to consider (default {DEFAULT_WINDOW_HOURS})")
    ap.add_argument("--dry-run", action="store_true",
                    help="print what would be done, do not call the model or write")
    args = ap.parse_args(argv)

    config = load_config(Path(args.config))
    if config is None:
        print("shadow_triage: no local_model_shadow block in config; nothing to do",
              file=sys.stderr)
        return 0

    rows = _read_tail(Path(args.log))
    since = time.time() - args.hours * 3600
    targets = failing_rows(rows, since_ts=since)

    if args.dry_run:
        print(f"shadow_triage: mode={config.mode} model={config.model} "
              f"would call for {len(targets)} failing rows in last "
              f"{args.hours}h (writing to {args.out})", file=sys.stderr)
        return 0

    result = run(config=config, rows=targets, out_path=Path(args.out))
    if result.get("error"):
        print(f"shadow_triage: {result['error']}", file=sys.stderr)
        return 2
    print(f"shadow_triage: mode={result['mode']} ran={result['ran']} "
          f"(out={args.out})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
