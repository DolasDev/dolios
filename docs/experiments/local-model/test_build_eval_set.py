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
        assert re.findall(r"^status:\s*(\w+)", r["prompt"], re.M) == ["proposed"], r["id"]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q", "-rN"]))
