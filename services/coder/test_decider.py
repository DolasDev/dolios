#!/usr/bin/env python3
"""Tests for the autonomous proposal decider (fake claude runner, temp repo).

Runs under pytest or standalone:  `python3 test_decider.py`.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import decider as d

PROPOSAL = "---\nstatus: proposed\n---\n\n# Try the thing\n\nbody\n"


def _repo(tmp) -> Path:
    root = Path(tmp)
    pdir = root / "proposals" / "dolios"
    pdir.mkdir(parents=True)
    (pdir / "2026-12-01-try.md").write_text(PROPOSAL)
    (pdir / "2026-11-01-old.md").write_text(
        "---\nstatus: abandoned\n---\n\n# An old idea\n")
    (root / "PRINCIPLES.md").write_text("# Mission\n\nUNIQUE-PRINCIPLE-MARKER\n")
    return root


def _runner(result_text, rc=0, calls=None):
    def run(cmd, cwd):
        if calls is not None:
            calls.append(cmd)
        return rc, json.dumps({"result": result_text, "total_cost_usd": 0.3}), "err"
    return run


def test_prompt_carries_principles_proposal_and_pipeline():
    with tempfile.TemporaryDirectory() as tmp:
        root = _repo(tmp)
        prompt = d.compose_prompt(root=root, repo="dolios",
                                  proposal_path="proposals/dolios/2026-12-01-try.md")
        assert "UNIQUE-PRINCIPLE-MARKER" in prompt
        assert "# Try the thing" in prompt
        assert "`abandoned` 2026-11-01-old: An old idea" in prompt
        assert "2026-12-01-try:" not in prompt  # the proposal itself is excluded


def test_valid_decision_is_returned_with_principles():
    with tempfile.TemporaryDirectory() as tmp:
        root = _repo(tmp)
        calls = []
        out = d.decide(root=root, repo="dolios",
                       proposal_path="proposals/dolios/2026-12-01-try.md",
                       runner=_runner('Reasoning...\n{"decision": "abandon", '
                                      '"reasoning": "Duplicates old idea.", '
                                      '"principles": ["YAGNI"]}', calls=calls))
        assert out == {"decision": "abandon", "reasoning": "Duplicates old idea.",
                       "principles": ["YAGNI"], "cost_usd": 0.3}
        assert calls[0][:2] == ["claude", "-p"]


def test_invalid_or_failed_calls_abstain():
    with tempfile.TemporaryDirectory() as tmp:
        root = _repo(tmp)
        kw = dict(root=root, repo="dolios",
                  proposal_path="proposals/dolios/2026-12-01-try.md")
        assert d.decide(**kw, runner=_runner('{"decision": "ship it"}'))["decision"] == "abstain"
        assert d.decide(**kw, runner=_runner("no json"))["decision"] == "abstain"
        assert d.decide(**kw, runner=_runner("x", rc=1))["decision"] == "abstain"
        missing = d.decide(root=root, repo="dolios", proposal_path="proposals/nope.md",
                           runner=_runner("x"))
        assert missing["decision"] == "abstain" and "not found" in missing["reasoning"]


def _run_standalone():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_standalone())
