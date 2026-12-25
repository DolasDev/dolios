#!/usr/bin/env python3
"""Regression tests for the `make coverage` recipe that CI's 3.13 cell runs.

They inspect `make -n` output (printed, never executed), so they need neither
coverage.py nor a nested run of the whole suite.

Runs under pytest, or standalone:  `python3 test_coverage_target.py`.
"""

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _coverage_run_command() -> str:
    recipe = subprocess.run(
        ["make", "-n", "--no-print-directory", "coverage"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout
    commands = re.findall(r"coverage run .*", recipe)
    assert len(commands) == 1, f"expected one `coverage run` in the recipe: {commands}"
    return commands[0]


def test_append_is_not_combined_with_parallel_mode():
    # coverage.py exits "Can't append to data files in parallel mode."
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    if config["tool"]["coverage"]["run"].get("parallel"):
        assert "--append" not in _coverage_run_command(), "--append with parallel = true"


def test_source_is_absolute_because_tests_run_from_their_service_dir():
    # A relative "services" resolves against the service dir after the `cd`,
    # matches nothing, and leaves "No data to report."
    match = re.search(r"--source=(\S+)", _coverage_run_command())
    assert match, "`coverage run` must override the relative source in pyproject.toml"
    assert Path(match.group(1)) == ROOT / "services"


def _run_standalone() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_standalone())
