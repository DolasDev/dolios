"""Tests for the background benchmark job. No network and no real model.

Run: `make localmodel-test`.
"""

from __future__ import annotations

import json
import sys
import time

import bench as b
import job as j
import pytest

MODEL = "m:1"


@pytest.fixture
def root(tmp_path):
    d = tmp_path / "docs" / "experiments" / "local-model"
    d.mkdir(parents=True)
    (d / "eval_set.jsonl").write_text("".join(
        json.dumps({"id": f"e{i}", "task_type": "t", "prompt": f"p{i}"}) + "\n"
        for i in range(4)))
    (d / "bench_models.txt").write_text(f"# comment\n\n{MODEL}\n")
    return tmp_path


class Server:
    """Fake Ollama. `fail_on` maps a prompt to the exception it raises."""

    def __init__(self, models=(MODEL,), fail_on=None):
        self.models, self.fail_on, self.prompts = list(models), fail_on or {}, []

    def __call__(self, url, body, timeout_s):
        if url.endswith("/api/tags"):
            return {"models": [{"name": m} for m in self.models]}
        if url.endswith("/api/version"):
            return {"version": "1"}
        if url.endswith("/api/pull"):
            self.models.append(body["model"])
            return {"status": "success"}
        self.prompts.append(body["prompt"])
        if body["prompt"] in self.fail_on:
            raise self.fail_on[body["prompt"]]
        return {"response": "ok", "eval_count": 1, "eval_duration": 1_000_000_000}


DOWN = b.HTTPError("network error: refused")


def test_full_run_writes_a_result_and_the_next_action_is_done(root):
    assert j.next_action(root) == ("start", MODEL)
    assert j.run(root, MODEL, http_client=Server()) == 0
    res = json.loads(j.result_path(root, MODEL).read_text())
    assert [e["id"] for e in res["entries"]] == ["e0", "e1", "e2", "e3"]
    assert res["num_entries"] == 4 and res["availability_pct"] == 100.0
    assert j.next_action(root) == ("done", None)


def test_killed_run_resumes_without_repeating_finished_entries(root):
    with pytest.raises(KeyboardInterrupt):
        j.run(root, MODEL, http_client=Server(fail_on={"p2": KeyboardInterrupt()}))
    assert not j.result_path(root, MODEL).exists()
    second = Server()
    assert j.run(root, MODEL, http_client=second) == 0
    assert second.prompts == ["p2", "p3"]
    res = json.loads(j.result_path(root, MODEL).read_text())
    assert len(res["entries"]) == 4 and res["resumed"] is True


def test_torn_checkpoint_line_is_ignored(root):
    with pytest.raises(KeyboardInterrupt):
        j.run(root, MODEL, http_client=Server(fail_on={"p1": KeyboardInterrupt()}))
    part = next(j.bench_dir(root).glob("*.partial.jsonl"))
    part.write_text(part.read_text() + '{"id": "e1", "o')
    second = Server()
    assert j.run(root, MODEL, http_client=second) == 0
    assert second.prompts == ["p1", "p2", "p3"]


def test_losing_the_server_stops_instead_of_recording_garbage(root):
    dead = Server(fail_on={f"p{i}": DOWN for i in range(1, 4)})
    assert j.run(root, MODEL, http_client=dead) == 1
    assert not j.result_path(root, MODEL).exists()
    second = Server()
    assert j.run(root, MODEL, http_client=second) == 0
    assert second.prompts == ["p1", "p2", "p3"]


def test_one_network_blip_is_recorded_as_an_error(root):
    assert j.run(root, MODEL, http_client=Server(fail_on={"p1": DOWN})) == 0
    res = json.loads(j.result_path(root, MODEL).read_text())
    assert res["availability_pct"] == 75.0


def test_missing_model_is_pulled(root):
    srv = Server(models=[])
    assert j.run(root, MODEL, http_client=srv) == 0 and srv.models == [MODEL]


def test_changed_eval_set_invalidates_the_result(root):
    j.run(root, MODEL, http_client=Server())
    with (root / j.EVAL_SET).open("a") as fh:
        fh.write(json.dumps({"id": "e9", "task_type": "t", "prompt": "p9"}) + "\n")
    assert j.next_action(root) == ("start", MODEL)
    srv = Server()
    j.run(root, MODEL, http_client=srv)
    assert len(srv.prompts) == 5


def test_only_one_job_at_a_time(root):
    with j.job_lock(root) as held:
        assert held
        assert j.next_action(root) == ("wait", None)
        srv = Server()
        assert j.run(root, MODEL, http_client=srv) == 0 and srv.prompts == []


def test_gives_up_after_repeated_starts_without_progress(root):
    spawned = []
    for _ in range(j.MAX_STALLED_STARTS):
        assert j.next_action(root) == ("start", MODEL)
        assert j.start(root, MODEL, spawn=lambda *a: spawned.append(a))["ok"]
    # One more action, so the tick can report it; then silence.
    assert j.next_action(root) == ("start", MODEL)
    res = j.start(root, MODEL, spawn=lambda *a: spawned.append(a))
    assert not res["ok"] and "gave up" in res["error"]
    assert len(spawned) == j.MAX_STALLED_STARTS
    assert j.next_action(root) == ("gave_up", None)


def test_progress_resets_the_stall_counter(root):
    for i in range(3):
        j.start(root, MODEL, spawn=lambda *a: None)
        with pytest.raises(KeyboardInterrupt):
            j.run(root, MODEL, http_client=Server(fail_on={f"p{i + 1}": KeyboardInterrupt()}))
    assert j.start(root, MODEL, spawn=lambda *a: None)["ok"]


def test_model_names_are_validated(root):
    for bad in ("../x", "a b", "--help", "m;rm", "a/../../b"):
        (root / j.MODELS).write_text(bad + "\n")
        with pytest.raises(ValueError):
            j.models(root)


def test_spawned_job_outlives_its_parent_and_does_not_hold_its_pipes(root):
    """The original bug: cron killed the tick and everything it waited on."""
    import subprocess
    marker = root / "done"
    child = f"import time,pathlib; time.sleep(1); pathlib.Path({str(marker)!r}).touch()"
    parent = ("import sys; sys.path.insert(0, {p!r}); import job, pathlib; "
              "job.spawn_detached([sys.executable, '-c', {c!r}], pathlib.Path({log!r}))"
              ).format(p=str(j.HERE), c=child, log=str(root / "log"))
    t0 = time.monotonic()
    subprocess.run([sys.executable, "-c", parent], capture_output=True, check=True)
    assert time.monotonic() - t0 < 0.9
    for _ in range(50):
        if marker.exists():
            return
        time.sleep(0.1)
    raise AssertionError("detached job did not finish")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-rN"]))
