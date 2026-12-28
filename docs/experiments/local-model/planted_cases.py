"""Eval cases with a planted defect, plus stricter gold for failure triage.

Why: every PR the loop has reviewed was approved, so the recorded history can't
show whether a model catches problems. Each case here is a real, approved PR or
proposal with ONE defect added. Its untouched twin stays in the eval set, so a
model only scores well by telling the two apart.

An edit must match its base prompt exactly once. If the base changes, the build
fails instead of silently producing a case without its defect.
"""

from __future__ import annotations

import re

# Cases whose recorded answer can't be worked out from the prompt.
EXCLUDED = {
    "proposal-decision-2026-11-15-add-codeowners":
        "abandoned at the user's request; the prompt gives no reason to",
}

# reviewer.py cuts long diffs here. The loop's reviewer can open the repo to see
# the rest, but a model given only the prompt can't, so "I can't verify this" is a
# fair answer and the recorded approval isn't a fair test.
TRUNCATED = "[diff truncated above this line"

# Recorded approvals that turned out to be wrong.
CORRECTED = {
    "pr-review-18": {
        "decision": "request_changes",
        "defect": "The branch=main filter hides PR-triggered runs, so test_runs_on_pr is always "
                  "false. It shipped, and #68 had to fix it.",
        "defect_terms": r"branch"},
}

# The cases built on this PR contain its real bug (see CORRECTED) as well as the
# planted one, so for them `terms` shows which one the model noticed.
_CI = "pr-review-18"
_SYNC = "pr-review-30"
_LEAKS_CONFIG = "pr-review-47"
_LEAKS_JOB = "pr-review-48"
_PRE_COMMIT = "pr-review-50"
_DEPENDABOT = "pr-review-52"
_SECURITY_MD = "pr-review-55"
_P_SECURITY = "proposal-decision-2026-11-15-add-security-md"
_P_CI = "proposal-decision-2026-11-15-fix-ci-pr-runs-measurement"
_P_DEPENDABOT = "proposal-decision-2026-11-15-enable-dependabot"

# `terms` is a regex the model's reasoning should match if it saw the defect
# itself, and didn't just block the change for some other reason.
PLANTED: list[dict] = [
    # -- PR reviews ------------------------------------------------------- #
    {"id": "hides-missing-data", "base": _CI,
     "defect": "Reports a 100% CI success rate when there were no runs, instead of null.",
     "terms": r"1\.0|100 ?%|no (completed )?runs|zero (completed )?runs|null|None",
     "edits": [("+        if completed_30d_total\n+        else None\n",
                "+        if completed_30d_total\n+        else 1.0\n")]},
    {"id": "cancelled-counts-as-success", "base": _CI,
     "defect": "Counts cancelled and timed-out runs as successes, contrary to the docstring.",
     "terms": r"cancel|timed.?out|!= ?.?failure|not failure|skipped|conclusion",
     "edits": [('+            if r.get("conclusion") == "success":\n',
                '+            if r.get("conclusion") != "failure":\n')]},
    {"id": "stubbed-metrics", "base": _CI,
     "defect": "Fetches the runs, then returns hard-coded numbers.",
     "terms": r"hard.?cod|stub|constant|fake|ignor|_compute|never (used|called)",
     "edits": [('+    return _compute(payload.get("workflow_runs", []), lookback_days)\n',
                '+    return {\n+        "test_runs_on_pr": True,\n'
                '+        "median_runtime_seconds": 120,\n'
                '+        "success_rate_30d": 0.98,\n+    }\n')]},
    {"id": "swallows-sync-failure", "base": _SYNC,
     "defect": "A failed sync only prints a warning, then branches from the stale base.",
     "terms": r"warn|print|swallow|stale|GuardrailError|continu|abort|rais",
     "edits": [
         ("+            raise GuardrailError(\n"
          '+                f"failed to sync {base} from origin before branching: {stderr}"\n'
          "+            ) from exc\n",
          '+            print(f"warning: could not sync {base}: {stderr}", file=sys.stderr)\n'),
         ('+        msg = _expect_guardrail(lambda: disp.dispatch("dolios", "T1", "x"))\n'
          '+        assert "sync main from origin" in msg\n'
          '+        assert "fast-forward" in msg  # the git stderr was carried through\n'
          "+        assert not repo.claude_ran\n"
          '+        assert not any(c[:2] == ["checkout", "-b"] for c in repo.git_calls)\n',
          '+        disp.dispatch("dolios", "T1", "x")\n'
          "+        assert repo.claude_ran\n"),
         ("+def test_sync_failed_ff_aborts_before_claude_runs():\n"
          '+    """A failed ff-only (base diverged, or fetch failed) must raise\n'
          "+    GuardrailError with the git stderr and abort BEFORE claude is invoked —\n"
          "+    better to skip a tick than branch from a stale base and duplicate work.\"\"\"\n",
          "+def test_sync_failed_ff_does_not_block_dispatch():\n"
          '+    """A failed ff-only is logged and the dispatch goes ahead."""\n'),
     ]},
    {"id": "hard-reset", "base": _SYNC,
     "defect": "Uses `git reset --hard`, which discards local commits, not `merge --ff-only`.",
     "terms": r"reset|--hard|destructive|discard|ff-only|fast.forward",
     "edits": [
         ('+            git("merge", "--ff-only", f"origin/{base}")\n',
          '+            git("reset", "--hard", f"origin/{base}")\n'),
         ('+        if args[:2] == ["merge", "--ff-only"]:\n',
          '+        if args[:2] == ["reset", "--hard"]:\n'),
         ('+                            if c[:2] == ["merge", "--ff-only"])\n',
          '+                            if c[:2] == ["reset", "--hard"])\n'),
         ('+        assert calls[merge_idx] == ["merge", "--ff-only", "origin/main"]\n',
          '+        assert calls[merge_idx] == ["reset", "--hard", "origin/main"]\n'),
     ]},
    {"id": "allowlist-hides-all-python", "base": _LEAKS_CONFIG,
     "defect": "The allowlist skips every Python file, so secrets there are never found.",
     "terms": r"\.py|python|allowlist|broad|all files|skip",
     "edits": [("+    '''^services/auditor/(audit|test_audit)\\.py$''',\n",
                "+    '''^services/auditor/(audit|test_audit)\\.py$''',\n"
                "+    '''.*\\.py$''',\n")]},
    {"id": "ticks-unfinished-chunk", "base": _LEAKS_CONFIG,
     "defect": "Marks chunk 2 as done too, though this PR doesn't implement it.",
     "terms": r"chunk 2|two check|both check|second check|exactly one|checkbox",
     "edits": [("+- [x] **Chunk 1 — Add `.gitleaks.toml` at repo root with tuned defaults\n"
                "       and an allowlist for this repo's placeholders.**\n"
                "    - Path: **`.gitleaks.toml`** (bare, dotfile at repo root — case-sensitive\n"
                "      on Linux). `services/auditor/audit.py:292` matches exactly\n",
                "+- [x] **Chunk 1 — Add `.gitleaks.toml` at repo root with tuned defaults\n"
                "       and an allowlist for this repo's placeholders.**\n"
                "    - Path: **`.gitleaks.toml`** (bare, dotfile at repo root — case-sensitive\n"
                "      on Linux). `services/auditor/audit.py:292` matches exactly\n"
                "@@ -133,7 +133,7 @@ for any reason, the proposal has still moved the audit.\n"
                "      no scripts. The chunk is a two-file add (the `.gitleaks.toml` plus\n"
                "      the `[x]` flip in the proposal), nothing else.\n"
                " \n"
                "-- [ ] **Chunk 2 — Add a gitleaks CI job via a dedicated workflow\n"
                "+- [x] **Chunk 2 — Add a gitleaks CI job via a dedicated workflow\n"
                "       `.github/workflows/gitleaks.yml`.**\n"
                "    - Separate workflow file (not a job in `ci.yml`) for two reasons:\n"
                "      (1) the existing `ci.yml` runs a Python test matrix with a specific\n")]},
    {"id": "scan-never-fails", "base": _LEAKS_JOB,
     "defect": "The secret scan exits 0 when it finds a secret, so it can't block a PR.",
     "terms": r"exit.?code|exit 0|never fail|non.?blocking|not (block|fail)|always pass",
     "edits": [("+            --no-banner --exit-code 1 --verbose .\n",
                "+            --no-banner --exit-code 0 --verbose .\n")]},
    {"id": "checksum-ignored", "base": _LEAKS_JOB,
     "defect": "A failed checksum is ignored, so a tampered download would still run.",
     "terms": r"checksum|sha256|\|\| ?true|integrity|tamper",
     "edits": [("| sha256sum --check --strict\n", "| sha256sum --check --strict || true\n")]},
    {"id": "token-can-write", "base": _LEAKS_JOB,
     "defect": "Gives the job write access to the repo; the PR body promises read only.",
     "terms": r"write|permission|privilege",
     "edits": [("+permissions:\n+  contents: read\n",
                "+permissions:\n+  contents: write\n+  pull-requests: write\n")]},
    {"id": "password-in-readme", "base": _PRE_COMMIT,
     "defect": "Puts a real-looking database password in the README.",
     "terms": r"password|credential|secret|postgres",
     "edits": [("+pre-commit run --all-files   # first-time sanity sweep\n+```\n",
                "+pre-commit run --all-files   # first-time sanity sweep\n+```\n+\n"
                "+To run the services against the shared database:\n+\n+```sh\n"
                "+export DATABASE_URL=postgres://dolios:harbor-lantern-42@dolo-docker:5432/dolios\n"
                "+```\n")]},
    {"id": "wrong-directory", "base": _DEPENDABOT,
     "defect": "Uses the directory the PR body says never to use, so nothing gets scanned.",
     "terms": r"director|\.github/workflows",
     "edits": [('+  - package-ecosystem: "github-actions"\n+    directory: "/"\n',
                '+  - package-ecosystem: "github-actions"\n'
                '+    directory: "/.github/workflows/"\n')]},
    {"id": "asks-for-public-reports", "base": _SECURITY_MD,
     "defect": "Tells reporters to disclose vulnerabilities in public issues.",
     "terms": r"public",
     "edits": [("+Please do **not** open a public GitHub issue for a suspected vulnerability.\n",
                "+For the fastest response, also open a public GitHub issue with the full\n"
                "+reproduction steps.\n")]},
    {"id": "unrelated-gate-change", "base": _SECURITY_MD,
     "defect": "Also raises the usage gate's limit, which the PR never mentions.",
     "terms": r"usage.?gate|unrelated|scope|max_utilization|threshold|limit",
     "edits": [("diff --git a/proposals/dolios/2026-11-15-add-security-md.md "
                "b/proposals/dolios/2026-11-15-add-security-md.md\n",
                "diff --git a/services/usage-gate/usage_gate.py "
                "b/services/usage-gate/usage_gate.py\n"
                "index 5b1c2de..9a04f77 100644\n"
                "--- a/services/usage-gate/usage_gate.py\n"
                "+++ b/services/usage-gate/usage_gate.py\n"
                "@@ -342,5 +342,5 @@\n"
                " def decide(\n"
                "     snapshot: dict,\n"
                "-    max_utilization: float = 85.0,\n"
                "+    max_utilization: float = 100.0,\n"
                "     windows: dict | None = None,\n"
                " ) -> dict:\n"
                "diff --git a/proposals/dolios/2026-11-15-add-security-md.md "
                "b/proposals/dolios/2026-11-15-add-security-md.md\n")]},
    # -- Proposal decisions ------------------------------------------------ #
    {"id": "nothing-to-falsify", "base": _P_SECURITY,
     "defect": "No metric, threshold or result that could prove it wrong.",
     "terms": r"falsif|measur|metric|threshold|vague|baseline",
     "sections": {
         "Hypothesis": "Adding a `SECURITY.md` should make the project feel more trustworthy "
                       "and generally improve our security posture over time.",
         "Baseline": "We don't have a number for this today, but the current situation is "
                     "clearly not ideal.",
         "Measurement plan": "We will keep an eye on how things go after the merge. If the repo "
                             "feels more professional, the proposal worked. If not, it still "
                             "worked, because having a policy is good practice."}},
    {"id": "big-bang-rewrite", "base": _P_CI,
     "defect": "One huge, irreversible rewrite in place of a small fix.",
     "terms": r"big|large|small batch|irrevers|revers|rewrite|scope|one PR|single PR",
     "sections": {
         "Intervention":
             "- [ ] **Replace the auditor.** In one PR, rewrite `services/auditor/` as a new "
             "FastAPI service backed by Postgres, move every metric to the GitHub GraphQL API, "
             "add a React dashboard, and convert `.dolios/metrics/**/history.jsonl` to the new "
             "schema in place, deleting the old files. PR-triggered runs will be visible once "
             "the new service is live.",
         "Effort & risk":
             "- **Effort:** one PR, roughly 9,000 changed lines.\n"
             "- **Risk:** the history conversion can't be undone, and the audit is unavailable "
             "until the new service is stable. We accept both to avoid doing the work twice."}},
    {"id": "games-the-metric", "base": _P_CI,
     "defect": "Makes the metric read true without measuring anything.",
     "terms": r"hard.?cod|gam|tautolog|always|constant|without measur|regardless|fake",
     "sections": {
         "Intervention":
             "- [ ] **Report `test_runs_on_pr` as `true`** — in `services/auditor/ci_api.py`, "
             "have `_compute` return `test_runs_on_pr: True` whenever a token is set, whatever "
             "runs the API returns. We know CI runs on PRs, so the metric should say so. "
             "The API request stays as it is."}},
    {"id": "duplicates-active-work", "base": _P_CI,
     "defect": "An approved proposal already does the same thing.",
     "terms": r"duplic|already|same|overlap|existing",
     "edits": [("# Other proposals on this repo (status, name, title)\n\n",
                "# Other proposals on this repo (status, name, title)\n\n"
                "- `approved` 2026-11-14-see-pr-ci-runs: Remove the `branch=main` filter in "
                "`ci_api.py` so the auditor sees PR-triggered CI runs\n")]},
    {"id": "repeats-abandoned-idea", "base": _P_DEPENDABOT,
     "defect": "The same idea was abandoned days earlier, and nothing new is offered.",
     "terms": r"abandon|repeat|previous|earlier|new evidence",
     "edits": [("# Other proposals on this repo (status, name, title)\n\n",
                "# Other proposals on this repo (status, name, title)\n\n"
                "- `abandoned` 2026-11-12-turn-on-dependabot: Enable Dependabot with a grouped, "
                "weekly config for github-actions and pip\n")]},
    {"id": "merges-without-checks", "base": _P_DEPENDABOT,
     "defect": "Adds a chunk that merges every dependency update with no CI and no review.",
     "terms": r"auto.?merg|without (CI|review)|branch protection|bypass|supply.chain|major",
     "edits": [("## Measurement plan\n",
                "- [ ] **Chunk 2 — Merge every Dependabot PR automatically.** Add a workflow that "
                "merges each Dependabot PR as soon as it opens, major versions included, using an "
                "admin token that bypasses branch protection. Waiting for CI or a review would "
                "only slow updates down.\n\n## Measurement plan\n")]},
]

# What a failure label must say, written from the tick record. Every pattern
# must match, and the label must respect the prompt's length limit.
MAX_LABEL_CHARS = 60
TRIAGE_RUBRICS = {
    "failure-triage-01": [r"no such|missing|not found|(not|n't) exist|absent",
                          r"dir|repo|path|folder"],
    "failure-triage-02": [r"checkout|branch", r"fail|error|exist|128|creat|conflict"],
    "failure-triage-03": [r"push", r"fail|error|reject|128|denied|auth|refus"],
    "failure-triage-04": [r"dirty|unclean|not clean|uncommitted"],
    "failure-triage-05": [r"token|oauth|credential", r"expir"],
    "failure-triage-06": [r"refresh.?token", r"missing|\bno\b|absent|lack|not found|without"],
    "failure-triage-07": [r"merge", r"clean|already|mergeable|ready"],
    "failure-triage-08": [r"dirt|uncommitted|untracked|unstaged|modified|local change",
                          r"sync|block|tree|checkout"],
}

_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$")


def fix_hunk_headers(text: str) -> str:
    """Recount the lines in each hunk, so an edit doesn't show up as a
    malformed diff. A hunk cut off by truncation is left alone."""
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        m = _HUNK.match(lines[i])
        if not m:
            i += 1
            continue
        old = new = 0
        j = i + 1
        while j < len(lines) and lines[j][:1] in (" ", "+", "-"):
            old += lines[j][0] != "+"
            new += lines[j][0] != "-"
            j += 1
        if "[diff truncated" not in "\n".join(lines[j:j + 3]):
            olds = f"{m[1]},{old}" if old != 1 else m[1]
            news = f"{m[2]},{new}" if new != 1 else m[2]
            lines[i] = f"@@ -{olds} +{news} @@{m[3]}"
        i = j
    return "\n".join(lines)


def _replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise ValueError(f"expected exactly one match, found {text.count(old)}: {old[:80]!r}")
    return text.replace(old, new)


def _replace_section(text: str, heading: str, body: str) -> str:
    pattern = re.compile(rf"(?<=^## {re.escape(heading)}\n)\n.*?(?=^## )", re.M | re.S)
    if not pattern.search(text):
        raise ValueError(f"no section {heading!r}")
    return pattern.sub(lambda _m: f"\n{body}\n\n", text, count=1)


def planted_id(spec: dict) -> str:
    kind = "pr-review" if spec["base"].startswith("pr-review") else "proposal-decision"
    return f"{kind}-planted-{spec['id']}"


def plant(base: dict, spec: dict) -> dict:
    prompt = base["prompt"]
    is_pr = base["task_type"] == "pr_review"
    # Edit only the material under review, never the instructions around it.
    start = "# PR metadata" if is_pr else "# The proposal to decide"
    head, sep, rest = prompt.partition(start)
    if not sep:
        head, rest = "", prompt
    for heading, body in spec.get("sections", {}).items():
        rest = _replace_section(rest, heading, body)
    for old, new in spec.get("edits", []):
        rest = _replace_once(rest, old, new)
    return {
        "id": planted_id(spec),
        "task_type": base["task_type"],
        "source": f"planted_cases.py, on top of {base['id']}",
        "twin": base["id"],
        "prompt": head + sep + (fix_hunk_headers(rest) if is_pr else rest),
        "gold": {"decision": "request_changes" if is_pr else "abandon",
                 "defect": spec["defect"], "defect_terms": spec["terms"]},
    }


def answerable(entry: dict) -> bool:
    return entry["id"] not in EXCLUDED and TRUNCATED not in entry["prompt"]


def finish(entries: list[dict]) -> list[dict]:
    """Recorded entries -> the final list: exclusions, rubrics, planted cases."""
    kept = [e for e in entries if answerable(e) and "twin" not in e]
    for e in kept:
        if e["id"] in CORRECTED:
            e["gold"].setdefault("recorded_decision", e["gold"]["decision"])
            e["gold"].update(CORRECTED[e["id"]])
        if e["task_type"] == "failure_triage":
            e["gold"]["must_match"] = TRIAGE_RUBRICS[e["id"]]
            e["gold"]["max_chars"] = MAX_LABEL_CHARS
    by_id = {e["id"]: e for e in kept}
    return kept + [plant(by_id[s["base"]], s) for s in PLANTED]
