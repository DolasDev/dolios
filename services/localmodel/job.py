#!/usr/bin/env python3
"""Run local-model benchmarks as a background job, outside the coder's tick.

Why: a full run takes about 3 hours, but cron kills a tick after 25 minutes.
On 2026-12-23 that cost #64 its review and blocked the ticks behind it.

How it fits together:
- `docs/experiments/local-model/bench_models.txt` lists the models to
  benchmark. That file is the whole request: add a model, get a result.
- A proposal chunk marked `(needs-bench)` waits until every listed model has a
  result for the current eval set. Until then the picker (backlog.py) emits
  `kind: job`, and the tick runs `job.py start`, which returns at once.
- The job checkpoints every entry, so a restart resumes where it stopped. A
  file lock allows one job at a time (the GPU serves one model).

Everything is written under `.dolios/bench/` (gitignored), never to tracked
files: a dirty checkout would block every tick. The chunk that uses a result
commits its own copy.

    python3 services/localmodel/job.py status
    python3 services/localmodel/job.py start --model qwen3.6:35b-a3b
    python3 services/localmodel/job.py reset --model …   # retry after giving up
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench  # noqa: E402

ROOT = HERE.parent.parent
EVAL_SET = Path("docs/experiments/local-model/eval_set.jsonl")
MODELS = Path("docs/experiments/local-model/bench_models.txt")
TIMEOUT_S = 450
PULL_TIMEOUT_S = 2 * 3600
MAX_STALLED_STARTS = 3  # starts in a row that finished no new entry
_MODEL_RE = re.compile(r"[A-Za-z0-9][\w.-]*(/[A-Za-z0-9][\w.-]*)*(:[\w.-]+)?")


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
def _valid(model: str) -> str:
    if not _MODEL_RE.fullmatch(model):
        raise ValueError(f"not a valid model name: {model!r}")
    return model


def models(root: Path) -> list[str]:
    lines = (root / MODELS).read_text(encoding="utf-8").splitlines()
    names = [ln.split("#", 1)[0].strip() for ln in lines]
    return [_valid(n) for n in names if n]


def bench_dir(root: Path) -> Path:
    d = root / ".dolios" / "bench"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _stem(root: Path, model: str) -> str:
    """Includes the eval set's hash, so changing the set starts a fresh run."""
    sha = hashlib.sha256((root / EVAL_SET).read_bytes()).hexdigest()[:8]
    return re.sub(r"[/:]", "-", _valid(model)) + "." + sha


def result_path(root: Path, model: str) -> Path:
    return bench_dir(root) / f"{_stem(root, model)}.json"


def _partial_path(root: Path, model: str) -> Path:
    return bench_dir(root) / f"{_stem(root, model)}.partial.jsonl"


def _starts_path(root: Path, model: str) -> Path:
    return bench_dir(root) / f"{_stem(root, model)}.starts.json"


def _read_partial(path: Path) -> dict[str, dict]:
    done: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):  # line torn by a kill
                rec = json.loads(line)
                done[rec["id"]] = rec
    return done


def _write_atomic(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_starts(root: Path, model: str) -> dict:
    try:
        return json.loads(_starts_path(root, model).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"starts": 0, "entries": 0, "gave_up": False}


@contextlib.contextmanager
def job_lock(root: Path) -> Iterator[bool]:
    """Yields whether we got the lock. The kernel drops it if the job dies, so
    it can't go stale the way a pid file can."""
    with (bench_dir(root) / "lock").open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


# --------------------------------------------------------------------------- #
# What should happen next (asked by the picker)
# --------------------------------------------------------------------------- #
def next_action(root: Path) -> tuple[str, str | None]:
    """("done"|"wait"|"gave_up", None) or ("start", model)."""
    missing = [m for m in models(root) if not result_path(root, m).exists()]
    if not missing:
        return "done", None
    with job_lock(root) as free:
        if not free:
            return "wait", None
    for model in missing:
        if not _read_starts(root, model)["gave_up"]:
            return "start", model
    return "gave_up", None


# --------------------------------------------------------------------------- #
# Start (called by the tick) and run (the detached process)
# --------------------------------------------------------------------------- #
def spawn_detached(cmd: list[str], log: Path) -> None:
    """New session, own stdio: it survives the tick being killed, and the tick
    doesn't wait on inherited pipes."""
    with log.open("a") as out:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                         start_new_session=True)


def start(root: Path, model: str,
          spawn: Callable[[list[str], Path], None] = spawn_detached) -> dict:
    with job_lock(root) as free:
        if not free:
            return {"ok": True, "state": "already running"}
        entries = len(_read_partial(_partial_path(root, model)))
        st = _read_starts(root, model)
        if entries > st["entries"]:
            st = {"starts": 0, "entries": entries, "gave_up": False}
        log = bench_dir(root) / "job.log"
        if st["starts"] >= MAX_STALLED_STARTS:
            st["gave_up"] = True
            _write_atomic(_starts_path(root, model), st)
            return {"ok": False, "error": (
                f"gave up benchmarking {model}: {st['starts']} starts in a row made "
                f"no progress. See {log}; then run `python3 services/localmodel/"
                f"job.py reset --model {model}` to retry.")}
        st["starts"] += 1
        _write_atomic(_starts_path(root, model), st)
    # Lock released first: the child takes it for as long as it runs.
    spawn([sys.executable, str(HERE / "job.py"), "--root", str(root),
           "run", "--model", model], log)
    return {"ok": True, "state": "started", "model": model, "entries_done": entries}


def run(root: Path, model: str,
        http_client: bench.HttpClient = bench.real_http_client,
        base_url: str = bench.DEFAULT_BASE_URL) -> int:
    with job_lock(root) as free:
        if not free:
            print("another benchmark job is running", file=sys.stderr)
            return 0
        eval_set = bench.load_eval_set(root / EVAL_SET)
        result, partial = result_path(root, model), _partial_path(root, model)
        prior = _read_partial(partial)
        # Rewrite what we could read, so new lines don't follow a torn one.
        with partial.open("w", encoding="utf-8") as fh:
            def save(rec: dict) -> None:
                fh.write(json.dumps(rec) + "\n")
                fh.flush()

            for rec in prior.values():
                save(rec)
            try:
                if not bench.check_availability(
                        base_url, model, http_client=http_client)["ok"]:
                    print(f"pulling {model}", file=sys.stderr, flush=True)
                    http_client(f"{base_url}/api/pull",
                                {"model": model, "stream": False}, PULL_TIMEOUT_S)
                out = bench.run_bench(
                    eval_set=eval_set, base_url=base_url, model=model,
                    timeout_s=TIMEOUT_S, http_client=http_client, prior=prior,
                    on_entry=lambda i, rec: save(rec), stop_when_unreachable=True)
            except bench.HTTPError as exc:
                print(f"stopped, will resume on the next start: {exc}", file=sys.stderr)
                return 1
        if "preflight_error" in out:
            print(out["preflight_error"], file=sys.stderr)
            return 1
        out["resumed"] = bool(prior)
        _write_atomic(result, out)
        partial.unlink()
        _starts_path(root, model).unlink(missing_ok=True)
        return 0


def status(root: Path) -> dict:
    total = len(bench.load_eval_set(root / EVAL_SET))
    action, _ = next_action(root)
    return {"next": action, "models": {
        m: {"finished": result_path(root, m).exists(),
            "result": str(result_path(root, m).relative_to(root)),
            "entries": f"{len(_read_partial(_partial_path(root, m)))}/{total}",
            "gave_up": _read_starts(root, m)["gave_up"]}
        for m in models(root)}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Background benchmark job.")
    ap.add_argument("--root", type=Path, default=ROOT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    for name in ("start", "run", "reset"):
        sub.add_parser(name).add_argument("--model", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(status(args.root), indent=2))
        return 0
    if args.cmd == "run":
        return run(args.root, args.model)
    if args.cmd == "reset":
        _starts_path(args.root, args.model).unlink(missing_ok=True)
        return 0
    res = start(args.root, args.model)
    print(json.dumps(res))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
