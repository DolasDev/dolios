"""Tests for the eval-set builder: a prompt must never contain its own answer.

Run: `make localmodel-test`.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import build_eval_set as b

DECIDED = """---
id:     dolios/x
status: done
opened:    2026-11-15
approved:  2026-11-16
done:      2026-12-01
---

# Adopt X

> **Decision (human, 2026-11-16): approved.** Go ahead,
> with one condition.

> An ordinary quote that must survive.

## Intervention

- [x] **Chunk one** - do it.

## Outcome

It worked: metric went false to true.
"""


def test_pre_decision_text_removes_every_trace_of_the_verdict():
    out = b.pre_decision_text(DECIDED)
    assert "Decision (" not in out
    assert "with one condition" not in out
    assert "status: proposed" in out
    assert re.search(r"^approved:\s+null$", out, re.M)
    assert re.search(r"^done:\s+null$", out, re.M)
    assert "- [ ] **Chunk one**" in out and "[x]" not in out
    assert "It worked" not in out
    assert "An ordinary quote that must survive." in out
    assert "opened:    2026-11-15" in out


def test_built_proposal_entries_do_not_leak_gold(tmp_path):
    d = tmp_path / "proposals" / "dolios"
    d.mkdir(parents=True)
    (d / "x.md").write_text(DECIDED)
    (tmp_path / "PRINCIPLES.md").write_text("principles")
    entries = b.build_proposal_decision_entries(tmp_path)
    assert [e["gold"]["decision"] for e in entries] == ["approved"]
    prompt = entries[0]["prompt"]
    assert "**Decision (" not in prompt
    assert "It worked" not in prompt  # nor via the recent-outcomes section


def test_committed_eval_set_does_not_leak_gold():
    path = Path(b.__file__).parent / "eval_set.jsonl"
    rows = [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]
    props = [r for r in rows if r["task_type"] == "proposal_decision"]
    assert props
    for r in props:
        assert "**Decision (" not in r["prompt"], r["id"]
        assert "Decision note)" not in r["prompt"], r["id"]
        assert "Amended (human" not in r["prompt"], r["id"]
        assert re.findall(r"^status:\s*(\w+)", r["prompt"], re.M) == ["proposed"], r["id"]


def _proposal(title, *, status, opened, approved="null", done="null", outcome="TBD"):
    note = f"> **Decision (human, {approved}): approved.** ok\n\n" if approved != "null" else ""
    return (f"---\nstatus: {status}\nopened: {opened}\napproved: {approved}\n"
            f"done: {done}\n---\n\n# {title}\n\n{note}## Outcome\n\n{outcome}\n")


def test_prompt_shows_other_proposals_as_of_the_decision_date(tmp_path):
    d = tmp_path / "proposals" / "dolios"
    d.mkdir(parents=True)
    (tmp_path / "PRINCIPLES.md").write_text("principles")
    (d / "target.md").write_text(DECIDED)  # decided 2026-11-16
    (d / "earlier.md").write_text(_proposal(
        "Earlier", status="done", opened="2026-10-01", approved="2026-10-02",
        done="2026-10-03", outcome="KNOWN-RESULT"))
    (d / "finished-later.md").write_text(_proposal(
        "Finished later", status="done", opened="2026-11-01", approved="2026-11-02",
        done="2026-12-20", outcome="HINDSIGHT-RESULT"))
    (d / "decided-later.md").write_text(_proposal(
        "Decided later", status="approved", opened="2026-11-15", approved="2026-12-20"))
    (d / "opened-later.md").write_text(_proposal(
        "Opened later", status="done", opened="2026-12-23", approved="2026-12-23",
        done="2026-12-23", outcome="SUPERSEDES-TARGET"))
    prompt = next(e["prompt"] for e in b.build_proposal_decision_entries(tmp_path)
                  if e["id"].endswith("target"))
    assert "KNOWN-RESULT" in prompt and "- `done` earlier" in prompt
    assert "HINDSIGHT-RESULT" not in prompt and "- `approved` finished-later" in prompt
    assert "- `proposed` decided-later" in prompt
    assert "opened-later" not in prompt and "SUPERSEDES-TARGET" not in prompt


def test_target_text_comes_from_before_the_decision(tmp_path):
    """Approvals often amend the body too, not just the Decision note."""
    import subprocess

    def commit(text):
        (d / "x.md").write_text(text)
        for cmd in (["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com",
                                   "commit", "-qm", "c"]):
            subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True)

    d = tmp_path / "proposals" / "dolios"
    d.mkdir(parents=True)
    (tmp_path / "PRINCIPLES.md").write_text("principles")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    proposed = b.pre_decision_text(DECIDED)
    commit(proposed.replace("do it.", "FIRST DRAFT"))
    commit(proposed.replace("do it.", "LAST DRAFT"))
    commit(DECIDED.replace("do it.", "AMENDED ON APPROVAL"))
    prompt = b.build_proposal_decision_entries(tmp_path)[0]["prompt"]
    assert "LAST DRAFT" in prompt
    assert "AMENDED ON APPROVAL" not in prompt and "FIRST DRAFT" not in prompt


def test_committed_prompts_do_not_mention_later_proposals():
    path = Path(b.__file__).parent / "eval_set.jsonl"
    for row in map(json.loads, path.read_text().splitlines()):
        if row["task_type"] != "proposal_decision" or "twin" in row:
            continue  # a planted case may cite an invented earlier proposal
        decided = re.search(r"\d{4}-\d\d-\d\d", row["gold"]["reasoning"]).group(0)
        context = row["prompt"].split("# Other proposals on this repo", 1)[1]
        listed = re.findall(r"^- `\w+` (\d{4}-\d\d-\d\d)", context, re.M)
        assert all(day <= decided for day in listed), row["id"]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q", "-rN"]))
