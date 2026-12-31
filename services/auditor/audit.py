#!/usr/bin/env python3
"""Repo health auditor for the Dolios fleet.

The deterministic half of the discovery loop: produces a structured snapshot of
code/architecture quality metrics for a repo, anchored in DORA / SPACE /
OpenSSF, and ranks the gaps. The output feeds the proposal-generation step
(where Claude Code reads this JSON + the repo + the web to propose
interventions) — see proposals/README.md for the full lifecycle.

MVP scope: this V0 uses **git + filesystem only** — no external tools required,
so it runs anywhere and the first audit can land in a clean PR without bringing
new install footprint to the host or container. Metrics whose proper measurement
requires external tooling (radon, interrogate, gitleaks, osv-scanner, OpenSSF
Scorecard, pytest --cov, CI logs) are deliberately reported as "not_measured"
with a pointer — adopting each tool will be its own proposal generated *from*
this audit, which is exactly the recursive bootstrap we want.

Usage:
  python3 audit.py --repo /path/to/repo --name dolios          # JSON to stdout
  python3 audit.py --repo /path/to/repo --name dolios --history .dolios/metrics/dolios/history.jsonl
  python3 audit.py --repo /path/to/repo --name dolios --gaps   # only the ranked gaps

Exit codes: 0 on success; 2 on a bad repo path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import ci_api
import coverage_api
import pr_api

SCHEMA_VERSION = 1

# Metrics deliberately not measured by V0 (no external tools / no API access).
# Surfaced as a structured top-level field so proposals and the picker can
# reason about them programmatically — replaces the free-text `_note` fields
# that the first proposal had to hand-quote. Adopting any of these tools is
# its own proposal.
NOT_MEASURED = [
    {"path": "ci.test_runs_on_pr", "tool": "GitHub Actions API", "needs": "GH_TOKEN env"},
    {"path": "ci.median_runtime_seconds", "tool": "GitHub Actions API", "needs": "GH_TOKEN env"},
    {"path": "ci.success_rate_30d", "tool": "GitHub Actions API", "needs": "GH_TOKEN env"},
    {"path": "testing.flake_rate", "tool": "CI re-run analysis", "needs": "CI history"},
    {"path": "docs.doc_coverage_percent", "tool": "interrogate", "needs": "new dep"},
    {"path": "security.real_secret_findings", "tool": "gitleaks", "needs": "new dep"},
    {"path": "security.openssf_scorecard_score", "tool": "scorecard-action", "needs": "CI"},
    {"path": "dependencies.vulnerable_count", "tool": "osv-scanner", "needs": "new dep"},
]

# How many days of history to scan for git-based metrics (commit cadence, sizes).
LOOKBACK_DAYS = 90

# Languages we recognize by extension; first-cut, expand as needed.
SOURCE_EXTS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "typescript": (".ts", ".tsx"),
    "go": (".go",),
    "rust": (".rs",),
    "java": (".java",),
    "shell": (".sh",),
    "yaml": (".yml", ".yaml"),
    "dockerfile": ("Dockerfile",),  # filename match, not extension
}

# Cheap secret patterns — meant to flag obvious leakage in the tree, NOT to
# replace a real scanner (gitleaks/trufflehog). False positives are expected;
# real adoption is a proposal output.
SECRET_PATTERNS = [
    ("aws_access_key_id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_pat", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("openai_key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("anthropic_key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("openrouter_key", re.compile(r"sk-or-[A-Za-z0-9-]{20,}")),
    ("generic_pem", re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----")),
]

# GitHub's `[bot]` convention appears in the local part of a commit-author
# email as `…[bot]@…` (e.g. `dependabot[bot]@users.noreply.github.com`). The
# `[` and `]` characters aren't valid in an RFC-5321 email local part, so
# human addresses can't structurally match; IGNORECASE guards any `[BOT]@`
# variant.
_BOT_EMAIL_RE = re.compile(r"\[bot\]@", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _iso(ts: float | None = None) -> str:
    ts = ts if ts is not None else datetime.now(UTC).timestamp()
    return datetime.fromtimestamp(int(ts), tz=UTC).isoformat().replace("+00:00", "Z")


def _git(repo: Path, *args: str) -> str:
    """Run a git command in the repo and return stdout. Empty on failure."""
    try:
        return subprocess.run(
            ["git", *args], cwd=repo, check=True, capture_output=True, text=True
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""


def _walk_source(repo: Path):
    """Yield repo-relative Paths for files under the repo, skipping VCS, vendor,
    and build dirs. Cheap heuristic — sufficient for ratio/extension counts."""
    skip_dirs = {".git", "node_modules", "venv", ".venv", "__pycache__",
                 ".pytest_cache", "dist", "build", ".tox", ".mypy_cache",
                 ".ruff_cache", ".idea", ".vscode"}
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        rel_root = Path(root).relative_to(repo)
        for f in files:
            yield rel_root / f


def _ext_lang(path: Path) -> str | None:
    name = path.name
    for lang, exts in SOURCE_EXTS.items():
        if any(name.endswith(e) or name == e for e in exts):
            return lang
    return None


def _word_count(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").split())
    except OSError:
        return 0


# --------------------------------------------------------------------------- #
# Audit sections — each returns a dict for one area
# --------------------------------------------------------------------------- #
def audit_commits(repo: Path) -> dict:
    """Commit cadence + size distribution over the lookback window.

    A proxy for the DORA 'working in small batches' capability — until we can
    read merged-PR sizes (needs gh + auth), commit shortstats are the cheap
    stand-in. Median commit lines-changed correlates with PR size in practice.
    """
    since = f"--since={LOOKBACK_DAYS}.days.ago"
    log = _git(repo, "log", since, "--pretty=tformat:===%H %ct", "--shortstat")
    if not log.strip():
        return {
            "count": 0,
            "lookback_days": LOOKBACK_DAYS,
            "note": "no commits in lookback window or not a git repo",
        }
    commits, sizes, authors = 0, [], set()
    cur = None
    for line in log.splitlines():
        if line.startswith("==="):
            if cur is not None:
                sizes.append(cur)
            commits += 1
            cur = 0
        elif "changed" in line and ("insertion" in line or "deletion" in line):
            ins = sum(int(m) for m in re.findall(r"(\d+) insertion", line))
            dels = sum(int(m) for m in re.findall(r"(\d+) deletion", line))
            cur = (cur or 0) + ins + dels
    if cur is not None:
        sizes.append(cur)
    # distinct authors
    authors_out = _git(repo, "log", since, "--pretty=format:%ae")
    authors = {a.strip() for a in authors_out.splitlines() if a.strip()}
    human_authors = {a for a in authors if not _BOT_EMAIL_RE.search(a)}
    return {
        "count": commits,
        "lookback_days": LOOKBACK_DAYS,
        "median_lines_changed": int(statistics.median(sizes)) if sizes else 0,
        "p95_lines_changed": (
            int(statistics.quantiles(sizes, n=20)[-1]) if len(sizes) >= 20
            else (max(sizes) if sizes else 0)
        ),
        "max_lines_changed": max(sizes) if sizes else 0,
        "distinct_authors": len(authors),
        "human_distinct_authors": len(human_authors),
    }


def _resolve_gh_repo(repo: Path, gh_repo: str | None) -> tuple[str, str] | None:
    """Pick the (owner, repo) tuple to query the GH Actions API with.

    Preference order: explicit `--gh-repo OWNER/REPO` flag → the `origin`
    remote parsed via `ci_api.parse_origin`. Returns None when neither is
    usable; the caller falls back to the null-shape metrics.
    """
    if gh_repo and "/" in gh_repo:
        owner, name = gh_repo.split("/", 1)
        if owner and name:
            return owner, name
    origin = _git(repo, "remote", "get-url", "origin").strip()
    return ci_api.parse_origin(origin)


def audit_ci(
    repo: Path,
    *,
    gh_repo: str | None = None,
    gh_token: str | None = None,
) -> dict:
    """Presence of automated CI — DORA's 'continuous integration' capability.

    The filesystem half (workflow files on disk) is always measured. The GH
    Actions API half (`test_runs_on_pr`, `median_runtime_seconds`,
    `success_rate_30d`) only runs when a token is supplied; otherwise the
    legacy null-with-`_note` shape is returned unchanged.
    """
    wf_dir = repo / ".github" / "workflows"
    workflows = sorted(wf_dir.glob("*.y*ml")) if wf_dir.exists() else []
    other_ci_files = (
        ".circleci/config.yml", ".gitlab-ci.yml", "azure-pipelines.yml", "Jenkinsfile",
    )
    out = {
        "github_actions_present": bool(workflows),
        "workflow_count": len(workflows),
        "workflow_files": [str(p.relative_to(repo)) for p in workflows],
        "other_ci_detected": any((repo / f).exists() for f in other_ci_files),
    }
    resolved = _resolve_gh_repo(repo, gh_repo) if gh_token else None
    if gh_token and resolved:
        api_metrics = ci_api.gh_ci_metrics(resolved[0], resolved[1], token=gh_token)
    else:
        api_metrics = ci_api.gh_ci_metrics("", "", token=None)
    out.update(api_metrics)
    return out


def audit_prs(
    repo: Path,
    *,
    gh_repo: str | None = None,
    gh_token: str | None = None,
) -> dict:
    """How long loop and Dependabot PRs wait — DORA's 'streamlining change
    approval' capability. Reported only; no gap is derived from it yet.
    """
    if not gh_token:
        return pr_api.not_measured()
    resolved = _resolve_gh_repo(repo, gh_repo)
    if not resolved:
        return pr_api.not_measured(
            "PR waiting time needs a GitHub repo; `origin` isn't one, so pass --gh-repo"
        )
    return pr_api.gh_pr_metrics(resolved[0], resolved[1], token=gh_token)


def audit_testing(
    repo: Path,
    *,
    gh_repo: str | None = None,
    gh_token: str | None = None,
) -> dict:
    """Test infrastructure presence + coverage % read from CI artifacts.

    The filesystem half (test/source file counts, pytest config) is always
    measured. The coverage half calls `coverage_api.gh_coverage` when a token
    is supplied; without a token (weekly offline audit), the null-with-`_note`
    shape is returned unchanged.
    """
    test_files, source_files = [], []
    test_re = re.compile(r"(^|/)(test_[^/]+\.py|.*_test\.py|.*\.test\.[jt]sx?)$")
    for rel in _walk_source(repo):
        lang = _ext_lang(rel)
        if not lang or lang in ("yaml", "dockerfile"):
            continue
        s = str(rel).replace("\\", "/")
        (test_files if test_re.search(s) else source_files).append(s)
    pytest_cfg_files = ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini")
    has_pytest_config = any((repo / p).exists() for p in pytest_cfg_files)
    out = {
        "test_files": len(test_files),
        "source_files": len(source_files),
        "test_to_source_ratio": (
            round(len(test_files) / len(source_files), 3) if source_files else None
        ),
        "pytest_config_present": has_pytest_config,
    }
    resolved = _resolve_gh_repo(repo, gh_repo) if gh_token else None
    if gh_token and resolved:
        cov = coverage_api.gh_coverage(resolved[0], resolved[1], token=gh_token)
    else:
        cov = coverage_api.gh_coverage("", "", token=None)
    out.update(cov)
    return out


def audit_docs(repo: Path) -> dict:
    """Doc presence and a coarse depth signal (word count)."""
    readme = repo / "README.md"
    return {
        "readme_present": readme.exists(),
        "readme_word_count": _word_count(readme) if readme.exists() else 0,
        "contributing_present": (repo / "CONTRIBUTING.md").exists(),
        "code_of_conduct_present": (repo / "CODE_OF_CONDUCT.md").exists(),
        "license_present": (
            (repo / "LICENSE").exists()
            or (repo / "LICENSE.md").exists()
            or (repo / "LICENSE.txt").exists()
        ),
        "security_md_present": (repo / "SECURITY.md").exists(),
        "codeowners_present": (
            (repo / "CODEOWNERS").exists()
            or (repo / ".github" / "CODEOWNERS").exists()
        ),
        "doc_coverage_measured": False,
        "_note": (
            "public-API docstring coverage (interrogate / similar) not measured in V0; "
            "planned as a proposal output"
        ),
    }


def audit_security(repo: Path) -> dict:
    """Cheap, regex-only secret sweep + presence checks for serious tools."""
    gitleaks_cfg = any((repo / p).exists() for p in (".gitleaks.toml", ".gitleaksignore"))
    findings: list[dict] = []
    for rel in _walk_source(repo):
        if str(rel).endswith((".bak",)) or rel.name == "audit.py":  # don't self-match
            continue
        try:
            text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for label, pat in SECRET_PATTERNS:
            if pat.search(text):
                findings.append({"file": str(rel), "pattern": label})
    return {
        "gitleaks_config_present": gitleaks_cfg,
        "regex_secret_findings": findings,
        "regex_secret_finding_count": len(findings),
        "osv_scanner_present": (repo / ".osv-scanner.toml").exists(),
        "openssf_scorecard_present": (
            (repo / ".github" / "workflows" / "scorecard.yml").exists()
        ),
        "_note": (
            "regex sweep is a placeholder for gitleaks (high FP rate by design); "
            "proper scanners are a proposal output"
        ),
    }


def audit_dependencies(repo: Path) -> dict:
    """Dependency-manifest presence — feeds the supply-chain / vuln-tracking story."""
    return {
        "python_pyproject_toml": (repo / "pyproject.toml").exists(),
        "python_requirements_txt": (repo / "requirements.txt").exists(),
        "python_setup_py": (repo / "setup.py").exists(),
        "node_package_json": (repo / "package.json").exists(),
        "dependabot_config": (
            (repo / ".github" / "dependabot.yml").exists()
            or (repo / ".github" / "dependabot.yaml").exists()
        ),
        "renovate_config": any(
            (repo / p).exists()
            for p in ("renovate.json", "renovate.json5", ".renovaterc")
        ),
        "_note": (
            "actual vulnerability count needs osv-scanner / Dependabot alerts; "
            "planned as a proposal output"
        ),
    }


def audit_iac(repo: Path) -> dict:
    """Infrastructure-as-Code surface — DORA 'deployment automation'."""
    has_dockerfile = any(p.name == "Dockerfile" for p in _walk_source(repo))
    has_compose = any(
        p.name.startswith("docker-compose") or p.name.startswith("compose.")
        for p in _walk_source(repo)
    )
    has_terraform = any(p.suffix == ".tf" for p in _walk_source(repo))
    has_helm = (repo / "Chart.yaml").exists() or any(
        p.parent.name == "templates" and p.suffix in (".yml", ".yaml")
        for p in _walk_source(repo)
    )
    has_ansible = (repo / "ansible").exists() or any(
        p.name in ("playbook.yml", "playbook.yaml") for p in _walk_source(repo)
    )
    has_makefile = (repo / "Makefile").exists() or (repo / "makefile").exists()
    return {
        "dockerfile_present": has_dockerfile,
        "compose_present": has_compose,
        "terraform_present": has_terraform,
        "helm_present": has_helm,
        "ansible_present": has_ansible,
        "makefile_present": has_makefile,
    }


# Loop-health ("ops") metrics — the autonomous-coder auditing its own loop.
# Only present for a repo that hosts the coder's tick log (dolios itself).
OPS_LOOKBACK_DAYS = 14
OPS_REPEAT_MIN = 3
# Changing any of these is how a loop fault gets fixed, so only failures
# AFTER the latest commit here count: an ops gap means "still happening on
# the current code" and clears by itself once a fix lands.
OPS_CODE_PATHS = ("services/coder", "services/usage-gate", "infra/hermes",
                  "employees")
OPS_REPEAT_SUMMARY = "Autonomous-coder loop keeps hitting the same failure"
OPS_DUPLICATE_SUMMARY = "Autonomous-coder loop opened duplicate PRs for one task"


def _watchdog():
    coder_dir = Path(__file__).resolve().parent.parent / "coder"
    if str(coder_dir) not in sys.path:
        sys.path.insert(0, str(coder_dir))
    import watchdog
    return watchdog


def audit_ops(repo: Path, *, now: float | None = None) -> dict:
    """Health of the autonomous-coder loop, from `.dolios/tick-log.jsonl`.

    Counts only ticks inside the lookback window AND after the latest commit
    to the loop's own code (`code_cutoff`). Reuses the watchdog's failure
    classification so the pager and the auditor agree on what a failure is.
    """
    log = repo / ".dolios" / "tick-log.jsonl"
    if not log.exists():
        return {"present": False}
    now = datetime.now(UTC).timestamp() if now is None else now
    raw = _git(repo, "log", "-1", "--format=%ct", "--", *OPS_CODE_PATHS).strip()
    code_cutoff = float(raw) if raw.isdigit() else 0.0
    since = max(now - OPS_LOOKBACK_DAYS * 86400, code_cutoff)

    rows = []
    with log.open() as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if float(r.get("ts", 0)) > since:
                rows.append(r)

    wd = _watchdog()
    counts: dict[str, int] = {}
    for r in rows:
        sig = wd.failure_signature(r)
        if sig:
            counts[sig] = counts.get(sig, 0) + 1
    repeated = sorted(
        ({"signature": s, "count": c} for s, c in counts.items()
         if c >= OPS_REPEAT_MIN),
        key=lambda d: (-d["count"], d["signature"]),
    )[:5]

    by_task: dict[str, set[str]] = {}
    for r in rows:
        ident = wd._task_identity(r)
        if ident and r.get("pr_url") and not r.get("pr_closed"):
            by_task.setdefault(ident, set()).add(r["pr_url"])
    duplicates = [{"task": t, "prs": sorted(u)}
                  for t, u in sorted(by_task.items()) if len(u) > 1]

    return {
        "present": True,
        "lookback_days": OPS_LOOKBACK_DAYS,
        "code_cutoff": _iso(code_cutoff) if code_cutoff else None,
        "ticks": len(rows),
        "failure_ticks": sum(counts.values()),
        "repeated_failures": repeated,
        "duplicate_pr_tasks": duplicates,
    }


def audit_repo_shape(repo: Path) -> dict:
    """Language mix + scale, for context on every other metric."""
    by_lang: dict[str, int] = {}
    total_files = 0
    for rel in _walk_source(repo):
        total_files += 1
        lang = _ext_lang(rel)
        if lang:
            by_lang[lang] = by_lang.get(lang, 0) + 1
    return {
        "total_tracked_files": total_files,
        "files_by_language": dict(sorted(by_lang.items(), key=lambda kv: -kv[1])),
    }


# --------------------------------------------------------------------------- #
# Gap derivation — frames every finding against a named capability/framework
# --------------------------------------------------------------------------- #
def _gap_id(area: str, summary: str) -> str:
    """Deterministic short id for a gap, so proposals can reference a specific
    finding (`gap_id: ci-7a3f9b2c1d`) without depending on position in the
    sorted list — which can shift as new gaps appear at the same severity."""
    h = hashlib.sha256(f"{area}::{summary}".encode()).hexdigest()[:10]
    return f"{area}-{h}"


def derive_gaps(metrics: dict) -> list[dict]:
    """Each gap names the framework capability it falls under, so proposals can
    cite the leading-indicator evidence (DORA Accelerate, OpenSSF Scorecard,
    NIST SSDF) instead of feeling arbitrary."""
    gaps: list[dict] = []

    ci, sec, docs, tests, deps = (
        metrics["ci"], metrics["security"], metrics["docs"],
        metrics["testing"], metrics["dependencies"],
    )

    success_rate = ci.get("success_rate_30d")
    if success_rate is not None and success_rate < 0.80:
        gaps.append({
            "area": "ci",
            "severity": "high",
            "frameworks": ["DORA: Test reliability"],
            "summary": f"CI success_rate_30d is {success_rate} (< 0.80)",
            "detail": (
                "Fewer than 80% of completed main-branch workflow runs in the last "
                "30 days succeeded — tests are flaky, main is broken on landing, or "
                "the workflow itself is unreliable. Threshold conservatively floored "
                "from DORA's 'elite' change-failure-rate band."
            ),
            "proposed_action": (
                "Investigate recent failing runs; stabilize or quarantine flaky "
                "tests and restore the green-main invariant before stacking more "
                "CI-gated proposals."
            ),
        })

    if not ci["github_actions_present"] and not ci["other_ci_detected"]:
        gaps.append({
            "area": "ci",
            "severity": "high",
            "frameworks": ["DORA: Continuous Integration", "DORA: Deployment Automation"],
            "summary": "No CI workflows detected",
            "detail": (
                "No .github/workflows/*.yml and no other CI config — "
                "there is no automated test/lint/security signal on PRs."
            ),
            "proposed_action": (
                "Adopt GitHub Actions; minimal first workflow runs the existing "
                "make test targets and a lint pass on PRs."
            ),
        })

    if not docs["license_present"]:
        gaps.append({
            "area": "compliance",
            "severity": "medium",
            "frameworks": ["NIST SSDF: PO.1 — define the security & compliance requirements"],
            "summary": "No LICENSE file",
            "detail": (
                "Repo has no LICENSE/LICENSE.md/LICENSE.txt — "
                "legally ambiguous reuse posture."
            ),
            "proposed_action": (
                "Add an explicit LICENSE (Apache-2.0 / MIT / proprietary, "
                "per the project's intent)."
            ),
        })

    if not docs["security_md_present"]:
        gaps.append({
            "area": "security",
            "severity": "medium",
            "frameworks": ["OpenSSF Scorecard: Security-Policy", "NIST SSDF: PO.1"],
            "summary": "No SECURITY.md",
            "detail": (
                "No vulnerability-disclosure policy — researchers have "
                "nowhere documented to report findings."
            ),
            "proposed_action": "Add SECURITY.md naming a reporting channel and a response SLA.",
        })

    human_authors = metrics["commits"].get("human_distinct_authors", 0)
    if not docs["codeowners_present"] and human_authors > 1:
        gaps.append({
            "area": "review",
            "severity": "low",
            "frameworks": ["DORA: Streamlining change approval"],
            "summary": "No CODEOWNERS",
            "detail": (
                f"Repo has {human_authors} distinct human commit authors "
                f"in the last {metrics['commits'].get('lookback_days', 90)} "
                "days but no CODEOWNERS routing — reviewers are assigned "
                "by whoever the PR author remembers to ping."
            ),
            "proposed_action": (
                "Add CODEOWNERS once CI is in place and required-reviews can enforce it."
            ),
        })

    if not sec["gitleaks_config_present"]:
        gaps.append({
            "area": "security",
            "severity": "medium",
            "frameworks": [
                "DORA: Shift-left security",
                "OpenSSF Scorecard: Token-Permissions / Pinned-Dependencies",
            ],
            "summary": "No secrets scanner configured",
            "detail": (
                "V0 audit's regex sweep is a placeholder; a real scanner "
                "(gitleaks/trufflehog) must run pre-commit and in CI."
            ),
            "proposed_action": (
                "Adopt gitleaks; add a pre-commit hook and a CI job. "
                "Tune .gitleaks.toml for this repo's patterns."
            ),
        })

    if sec["regex_secret_finding_count"] > 0:
        gaps.append({
            "area": "security",
            "severity": "high",
            "frameworks": ["DORA: Shift-left security"],
            "summary": (
                f"V0 regex sweep found {sec['regex_secret_finding_count']} "
                "possible secret(s)"
            ),
            "detail": (
                "These are likely false positives (the V0 patterns are "
                "conservative) but must be triaged."
            ),
            "proposed_action": (
                "Triage the regex hits; adopt gitleaks for proper detection "
                "(see secrets-scanner gap)."
            ),
        })

    if not sec["openssf_scorecard_present"]:
        gaps.append({
            "area": "security",
            "severity": "low",
            "frameworks": ["OpenSSF Scorecard"],
            "summary": "No OpenSSF Scorecard workflow",
            "detail": "Without Scorecard there's no continuous, comparable security-posture score.",
            "proposed_action": "Add the official scorecard-action workflow once basic CI exists.",
        })

    if not deps["dependabot_config"] and not deps["renovate_config"]:
        gaps.append({
            "area": "supply_chain",
            "severity": "medium",
            "frameworks": [
                "DORA: Shift-left security",
                "OpenSSF Scorecard: Dependency-Update-Tool",
            ],
            "summary": "No dependency-update tool configured",
            "detail": (
                "No Dependabot or Renovate config — vulnerable transitive "
                "updates won't be flagged automatically."
            ),
            "proposed_action": (
                "Enable Dependabot (free for GitHub repos); grouping rules to avoid noise."
            ),
        })

    # Self-healing: once `make coverage` uploads a `coverage-json` artifact on
    # a successful main-branch CI run and the auditor can read it,
    # coverage_measured flips to True and this gap stops firing. The (area,
    # summary) pair is preserved verbatim so the gap_id stays
    # `testing-b2bebce2d9` across the measurement upgrade.
    if not tests.get("coverage_measured"):
        gaps.append({
            "area": "testing",
            "severity": "medium",
            "frameworks": ["DORA: Test automation"],
            "summary": "No test-coverage measurement",
            "detail": (
                "CI didn't produce a coverage artifact on the most recent "
                "main-branch run — the auditor had nothing to read, so drift "
                "can't be seen."
            ),
            "proposed_action": (
                "Add coverage.py to the pytest runs in CI; publish a per-PR "
                "summary; track median over time."
            ),
        })

    # CI exists but isn't observed running on PRs — the gate auto-merge relies
    # on. (May also be a measurement fault in ci_api; the proposal decides.)
    if ci["github_actions_present"] and ci.get("test_runs_on_pr") is False:
        gaps.append({
            "area": "ci",
            "severity": "medium",
            "frameworks": ["DORA: Continuous Integration", "OpenSSF Scorecard: CI-Tests"],
            "summary": "CI runs not observed on pull requests",
            "detail": (
                "ci.test_runs_on_pr is false: no pull_request-triggered workflow "
                "runs found in the Actions API sample. Either CI doesn't gate PRs, "
                "or the measurement misses them (see memory 0003 — runs filtered "
                "by branch=main exclude PR-head runs)."
            ),
            "proposed_action": (
                "Confirm whether workflows trigger on pull_request; fix the "
                "trigger or the measurement so the metric reflects reality."
            ),
        })

    ops = metrics.get("ops") or {}
    if ops.get("repeated_failures"):
        top = "; ".join(f"{d['count']}x {d['signature']}"
                        for d in ops["repeated_failures"])
        gaps.append({
            "area": "ops",
            "severity": "high",
            "frameworks": ["SRE: Eliminating toil", "DORA: Monitoring and observability"],
            "summary": OPS_REPEAT_SUMMARY,
            "detail": (
                f"Since the latest loop-code change ({ops.get('code_cutoff')}), "
                f"the same failure recurred >= {OPS_REPEAT_MIN} times: {top}. "
                "Source: .dolios/tick-log.jsonl (per-host)."
            ),
            "proposed_action": (
                "Root-cause the most frequent failure signature in the coder's "
                "own code (services/coder, usage-gate, cron wrappers) and fix it "
                "so ticks either make progress or hold for a legitimate reason."
            ),
        })
    if ops.get("duplicate_pr_tasks"):
        dup = "; ".join(f"{d['task']} -> {', '.join(d['prs'])}"
                        for d in ops["duplicate_pr_tasks"])
        gaps.append({
            "area": "ops",
            "severity": "high",
            "frameworks": ["SRE: Eliminating toil", "DORA: Working in small batches"],
            "summary": OPS_DUPLICATE_SUMMARY,
            "detail": (
                f"Since the latest loop-code change ({ops.get('code_cutoff')}), "
                f"one task produced several PRs: {dup}. The loop is acting on "
                "stale state."
            ),
            "proposed_action": (
                "Find why the picker re-selected work that already had a PR "
                "(stale checkout, missing idempotency) and fix it in the loop."
            ),
        })

    # Stable order by severity then area, so audit diffs in PRs are readable.
    rank = {"high": 0, "medium": 1, "low": 2}
    gaps.sort(key=lambda g: (rank.get(g["severity"], 9), g["area"]))
    # Stamp a stable id on each so proposals can reference the specific gap.
    for g in gaps:
        g["gap_id"] = _gap_id(g["area"], g["summary"])
    return gaps


# --------------------------------------------------------------------------- #
# Top-level
# --------------------------------------------------------------------------- #
def run(
    repo: Path,
    name: str,
    *,
    gh_repo: str | None = None,
    gh_token: str | None = None,
) -> dict:
    metrics = {
        "commits": audit_commits(repo),
        "ci": audit_ci(repo, gh_repo=gh_repo, gh_token=gh_token),
        "prs": audit_prs(repo, gh_repo=gh_repo, gh_token=gh_token),
        "testing": audit_testing(repo, gh_repo=gh_repo, gh_token=gh_token),
        "docs": audit_docs(repo),
        "security": audit_security(repo),
        "dependencies": audit_dependencies(repo),
        "iac": audit_iac(repo),
        "shape": audit_repo_shape(repo),
        "ops": audit_ops(repo),
    }
    # When the GH Actions API half returned real numbers, drop the ci.* rows
    # from `not_measured` — they've graduated.
    not_measured = list(NOT_MEASURED)
    if metrics["ci"].get("success_rate_30d") is not None:
        not_measured = [e for e in not_measured if not e["path"].startswith("ci.")]
    return {
        "schema_version": SCHEMA_VERSION,
        "audited_at": _iso(),
        "repo": name,
        "repo_path": str(repo),
        "git_head": _git(repo, "rev-parse", "HEAD").strip() or None,
        "git_branch": _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() or None,
        "metrics": metrics,
        "gaps": derive_gaps(metrics),
        # Machine-readable list of metrics V0 doesn't compute, with the tool
        # each one needs — replaces the free-text `_note` fields, lets the
        # picker pick "adopt tool X" proposals deterministically.
        "not_measured": not_measured,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Repo health auditor (DORA/SPACE/OpenSSF-anchored).",
    )
    ap.add_argument("--repo", required=True, help="path to the repo to audit")
    ap.add_argument(
        "--name", required=True, help="short logical name (used in history path + JSON)",
    )
    ap.add_argument("--history", help="append the snapshot to this JSONL history file")
    ap.add_argument("--gaps", action="store_true", help="emit only the ranked gaps")
    ap.add_argument(
        "--gh-repo",
        help=(
            "OWNER/REPO for the GH Actions API half of audit_ci "
            "(falls back to parsing `origin`). Only consulted when GH_TOKEN is set."
        ),
    )
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(json.dumps({"ok": False, "error": f"no such directory: {repo}"}), file=sys.stderr)
        return 2

    snapshot = run(
        repo,
        args.name,
        gh_repo=args.gh_repo,
        gh_token=os.environ.get("GH_TOKEN"),
    )
    out = snapshot["gaps"] if args.gaps else snapshot
    print(json.dumps(out, indent=2))

    if args.history:
        hp = Path(args.history)
        hp.parent.mkdir(parents=True, exist_ok=True)
        with hp.open("a") as fh:
            fh.write(json.dumps(snapshot) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
