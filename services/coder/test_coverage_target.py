#!/usr/bin/env python3
"""Regression tests for the `make coverage` recipe that CI's 3.13 cell runs.

They work from `make -n` output, at most running it with a stub python3, so they
need neither coverage.py nor a nested run of the whole suite.

Runs under pytest, or standalone:  `python3 test_coverage_target.py`.
"""

import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _recipe() -> str:
    if shutil.which("make") is None:  # the coder's container has no make
        raise unittest.SkipTest("make is not installed")
    return subprocess.run(
        ["make", "-n", "--no-print-directory", "coverage"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout


def _coverage_run_command() -> str:
    recipe = _recipe()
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


def test_every_service_with_tests_is_run():
    # Coverage counts all of services/, so a service left out reads as 0 %.
    listed = re.search(r"for svc in ([^;]+);", _recipe()).group(1).split()
    with_tests = {f"services/{p.parent.name}" for p in ROOT.glob("services/*/test_*.py")}
    assert set(listed) == with_tests, f"not in the recipe: {with_tests - set(listed)}"


def test_a_failed_report_fails_the_target():
    recipe = _recipe()
    with tempfile.TemporaryDirectory() as tmp:
        for report in ("json", "xml", "report"):
            # Stand in for python3: everything succeeds except this report.
            stub = Path(tmp) / "python3"
            stub.write_text(f'#!/bin/sh\n[ "$3" = {report} ] && exit 1\nexit 0\n')
            stub.chmod(0o755)
            tail = recipe[recipe.index("export COVERAGE_FILE"):]
            got = subprocess.run(["/bin/sh", "-c", tail], cwd=ROOT, capture_output=True,
                                 env={"PATH": f"{tmp}:/usr/bin:/bin"})
            assert got.returncode != 0, f"`coverage {report}` failed but the target passed"


def test_checks_are_skipped_without_make():
    real, shutil.which = shutil.which, lambda _name: None
    try:
        _recipe()
    except unittest.SkipTest:
        return
    finally:
        shutil.which = real
    raise AssertionError("expected a skip")


def _run_standalone() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except unittest.SkipTest as exc:
            print(f"SKIP {fn.__name__}: {exc}")
        except Exception as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_standalone())
