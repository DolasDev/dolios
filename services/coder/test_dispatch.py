#!/usr/bin/env python3
"""Guardrail tests for the coder dispatcher — all side effects mocked.

These lock in the safety properties: the dispatcher must refuse to act when the
gate holds, when a repo isn't allowlisted, on a dirty tree, or over budget; it
must always move off the base branch before running Claude Code; and it must
open a PR, never merge. Runs under pytest or standalone:
`python3 test_dispatch.py`.
"""

import json
import os
import subprocess
import tempfile

import dispatch as d


class FakeRepo:
    """Stateful fake backing the git/claude/gh runners."""

    def __init__(self, *, initial_dirty=False, claude_changes=True,
                 cost=0.5, checkout_works=True,
                 fail_sync_fetch=False, fail_sync_ff=False):
        self.branch = "main"
        self.initial_dirty = initial_dirty
        self.claude_changes = claude_changes
        self.cost = cost
        self.checkout_works = checkout_works
        # Simulate `git fetch origin <base>` / `git merge --ff-only` failing —
        # mirrors how `_real_git` surfaces it (CalledProcessError, stderr set).
        self.fail_sync_fetch = fail_sync_fetch
        self.fail_sync_ff = fail_sync_ff
        self.claude_ran = False
        self.git_calls = []
        self.gh_calls = []
        self.pushed = False
        self.committed = False

    def git(self, args, cwd):
        self.git_calls.append(args)
        if args[:2] == ["status", "--porcelain"]:
            if not self.claude_ran:
                return " M file\n" if self.initial_dirty else ""
            # After commit, working tree is clean (no further dirty status).
            if self.committed:
                return ""
            return " M changed.py\n" if self.claude_changes else ""
        if args and args[0] == "checkout":
            if "-b" in args:
                if self.checkout_works:
                    self.branch = args[2]
            elif len(args) >= 2:
                # `git checkout <branch>` — used by the cleanup HEAD reset
                # and by the pre-branch sync when HEAD isn't on base.
                self.branch = args[1]
            return ""
        if args[:1] == ["rev-parse"]:
            return self.branch + "\n"
        if args[:2] == ["fetch", "origin"]:
            if self.fail_sync_fetch:
                raise subprocess.CalledProcessError(
                    returncode=1, cmd=["git", *args], output="",
                    stderr="fatal: could not fetch origin\n",
                )
            return ""
        if args[:2] == ["merge", "--ff-only"]:
            if self.fail_sync_ff:
                raise subprocess.CalledProcessError(
                    returncode=1, cmd=["git", *args], output="",
                    stderr="fatal: Not possible to fast-forward, aborting.\n",
                )
            return ""
        if args and args[0] == "commit":
            self.committed = True
            return ""
        if args and args[0] == "push":
            self.pushed = True
            return ""
        return ""

    def claude(self, instructions, cwd):
        self.claude_ran = True
        self.last_claude_prompt = instructions
        return {"total_cost_usd": self.cost, "is_error": False}

    def gh(self, args, cwd):
        self.gh_calls.append(args)
        return "https://github.com/dolas/dolios/pull/1"


def make(tmp, repo, *, gate="dispatch", ledger_seed=None,
         per_run=2.0, per_5h=10.0, allow=True, now=1_000_000.0):
    """Build a (Config, Runners, Dispatcher) wired to a fake repo."""
    repo_path = os.path.join(tmp, "repo")
    os.makedirs(os.path.join(repo_path, ".git"), exist_ok=True)
    ledger = os.path.join(tmp, "ledger.jsonl")
    if ledger_seed is not None:
        with open(ledger, "w") as fh:
            for ts, cost in ledger_seed:
                fh.write(json.dumps({"ts": ts, "cost_usd": cost}) + "\n")
    cfg = d.Config(
        allowlist={"dolios": repo_path} if allow else {},
        base_branch="main", branch_prefix="auto/coder",
        budget=d.Budget(max_cost_usd_per_run=per_run,
                        max_cost_usd_per_5h=per_5h, ledger_path=ledger),
    )
    runners = d.Runners(
        gate_decide=lambda: {"decision": gate, "reason": "test"},
        git=repo.git, claude=repo.claude, gh=repo.gh, now=lambda: now,
    )
    return cfg, runners, d.Dispatcher(cfg, runners)


def _expect_guardrail(fn):
    try:
        fn()
    except d.GuardrailError as exc:
        return str(exc)
    raise AssertionError("expected GuardrailError, none raised")


def test_config_load_expands_env_vars_in_allowlist_paths():
    """`${REPOS_ROOT}` style references in coder.yaml expand against os.environ
    so the same file works on host and inside the container."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "coder.yaml")
        with open(cfg_path, "w") as fh:
            fh.write("allowlist:\n  dolios: ${REPOS_ROOT}/dolios\n"
                     "  pegasus: ${REPOS_ROOT}/pegasus\n")
        os.environ["REPOS_ROOT"] = "/opt/data/repos"
        try:
            cfg = d.Config.load(cfg_path)
        finally:
            del os.environ["REPOS_ROOT"]
        assert cfg.allowlist["dolios"] == "/opt/data/repos/dolios"
        assert cfg.allowlist["pegasus"] == "/opt/data/repos/pegasus"


def test_config_load_leaves_unknown_vars_literal_not_empty():
    """A typo'd env var must NOT collapse to empty (would silently break the
    allowlist); leave the literal ${VAR} so the path becomes a noisy invalid."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "coder.yaml")
        with open(cfg_path, "w") as fh:
            fh.write("allowlist:\n  dolios: ${PROBABLY_TYPO}/dolios\n")
        cfg = d.Config.load(cfg_path)
        assert cfg.allowlist["dolios"] == "${PROBABLY_TYPO}/dolios"


def test_hold_aborts_before_any_work():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo()
        _, _, disp = make(tmp, repo, gate="hold")
        msg = _expect_guardrail(lambda: disp.dispatch("dolios", "T1", "do thing"))
        assert "gate holds" in msg
        assert not repo.claude_ran and not repo.gh_calls


def test_non_allowlisted_repo_refused():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo()
        _, _, disp = make(tmp, repo)
        msg = _expect_guardrail(lambda: disp.dispatch("not-allowed", "T1", "x"))
        assert "allowlist" in msg
        assert not repo.claude_ran


def test_dirty_tree_refused():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo(initial_dirty=True)
        _, _, disp = make(tmp, repo)
        msg = _expect_guardrail(lambda: disp.dispatch("dolios", "T1", "x"))
        assert "not clean" in msg
        assert not repo.claude_ran


HIST = ".dolios/metrics/dolios/history.jsonl"


class FakeRepoWithRuntimeState(FakeRepo):
    """Tree carries uncommitted fleet runtime state (an audit row) before the
    run starts. `claude_touches_history` simulates a remeasure run appending
    to it; `claude_changes` controls whether claude edits anything else."""

    def __init__(self, repo_path, *, claude_touches_history=False, **kw):
        super().__init__(**kw)
        self.repo_path = repo_path
        self.claude_touches_history = claude_touches_history
        self.resets = []
        hist = os.path.join(repo_path, HIST)
        os.makedirs(os.path.dirname(hist), exist_ok=True)
        with open(hist, "w") as fh:
            fh.write('{"row": "audit-tick"}\n')

    def git(self, args, cwd):
        self.git_calls.append(args)
        if args[:2] == ["status", "--porcelain"]:
            lines = [f" M {HIST}"]
            if self.claude_ran and self.claude_changes and not self.committed:
                lines.append(" M changed.py")
            return "\n".join(lines) + "\n"
        if args and args[0] == "reset":
            self.resets.append(args[-1])
            return ""
        self.git_calls.pop()
        return super().git(args, cwd)

    def claude(self, instructions, cwd):
        out = super().claude(instructions, cwd)
        if self.claude_touches_history:
            with open(os.path.join(self.repo_path, HIST), "a") as fh:
                fh.write('{"row": "remeasure"}\n')
        return out


def test_runtime_state_does_not_block_and_stays_out_of_commit():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepoWithRuntimeState(os.path.join(tmp, "repo"))
        _, _, disp = make(tmp, repo)
        rec = disp.dispatch("dolios", "T1", "x")
        assert repo.claude_ran and repo.committed and rec["pr_url"]
        # untouched audit row was un-staged → not part of the work commit
        assert repo.resets == [HIST]
        # cleanup still returned HEAD to base despite the leftover state
        assert repo.branch == "main"


def test_runtime_state_alone_is_not_a_change():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepoWithRuntimeState(os.path.join(tmp, "repo"),
                                        claude_changes=False)
        _, _, disp = make(tmp, repo)
        rec = disp.dispatch("dolios", "T1", "x")
        assert repo.claude_ran
        assert not repo.committed and not rec["committed"] and not rec["pr_url"]


def test_runtime_state_changed_by_run_is_committed():
    """remeasure appends to history.jsonl itself — that must ship."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepoWithRuntimeState(os.path.join(tmp, "repo"),
                                        claude_changes=False,
                                        claude_touches_history=True)
        _, _, disp = make(tmp, repo)
        rec = disp.dispatch("dolios", "T1", "x")
        assert repo.committed and rec["pr_url"]
        assert repo.resets == []


def test_non_runtime_dirt_still_blocks_and_is_named():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo(initial_dirty=True)
        _, _, disp = make(tmp, repo)
        msg = _expect_guardrail(lambda: disp.dispatch("dolios", "T1", "x"))
        assert "not clean" in msg and "file" in msg


def test_budget_precheck_blocks():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo()
        # Already at/over the cap in-window → a new run is blocked at preflight.
        _, _, disp = make(tmp, repo, per_5h=10.0,
                          ledger_seed=[(1_000_000.0 - 60, 10.5)])
        msg = _expect_guardrail(lambda: disp.dispatch("dolios", "T1", "x"))
        assert "budget exhausted" in msg
        assert not repo.claude_ran


def test_old_ledger_entries_fall_out_of_window():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo()
        # 9.5 spent but 6h ago — outside the 5h window, so it does NOT block.
        _, _, disp = make(tmp, repo, per_5h=10.0,
                          ledger_seed=[(1_000_000.0 - 6 * 3600, 9.5)])
        rec = disp.dispatch("dolios", "T1", "x")
        assert repo.claude_ran and rec["pr_url"]


def test_happy_path_branches_runs_and_opens_pr():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo(cost=0.5)
        _, _, disp = make(tmp, repo)
        rec = disp.dispatch("dolios", "TASK-1", "fix the thing")
        # rec captures the work branch name
        assert rec["branch"].startswith("auto/coder/TASK-1")
        # finally-block cleanup returned HEAD to base for the next tick
        assert repo.branch == "main"
        assert repo.claude_ran and repo.committed and repo.pushed
        # opened a PR, never merged
        assert any(c[:2] == ["pr", "create"] for c in repo.gh_calls)
        assert all("merge" not in c for c in repo.gh_calls)
        assert rec["pr_url"] and not rec["over_run_budget"]
        # ledger recorded the spend
        with open(disp.cfg.budget.ledger_path) as fh:
            assert json.loads(fh.readline())["cost_usd"] == 0.5


def test_sync_fetches_and_ff_merges_before_checkout_b():
    """Before `git checkout -b`, the dispatcher must fetch origin/<base> and
    ff-merge it into the target repo's base — never branch from a stale base
    (that's what spawned duplicate PRs; see 2026-11-14 sync-base proposal)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo()
        _, _, disp = make(tmp, repo)
        disp.dispatch("dolios", "TASK-1", "fix the thing")
        calls = repo.git_calls
        fetch_idx    = next(i for i, c in enumerate(calls)
                            if c[:2] == ["fetch", "origin"])
        merge_idx    = next(i for i, c in enumerate(calls)
                            if c[:2] == ["merge", "--ff-only"])
        checkout_idx = next(i for i, c in enumerate(calls)
                            if c[:2] == ["checkout", "-b"])
        assert fetch_idx < merge_idx < checkout_idx
        assert calls[fetch_idx] == ["fetch", "origin", "main"]
        assert calls[merge_idx] == ["merge", "--ff-only", "origin/main"]


def test_sync_failed_ff_aborts_before_claude_runs():
    """A failed ff-only (base diverged, or fetch failed) must raise
    GuardrailError with the git stderr and abort BEFORE claude is invoked —
    better to skip a tick than branch from a stale base and duplicate work."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo(fail_sync_ff=True)
        _, _, disp = make(tmp, repo)
        msg = _expect_guardrail(lambda: disp.dispatch("dolios", "T1", "x"))
        assert "sync main from origin" in msg
        assert "fast-forward" in msg  # the git stderr was carried through
        assert not repo.claude_ran
        assert not any(c[:2] == ["checkout", "-b"] for c in repo.git_calls)


def test_never_moves_off_base_guardrail():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo(checkout_works=False)  # simulate checkout not moving HEAD
        _, _, disp = make(tmp, repo)
        msg = _expect_guardrail(lambda: disp.dispatch("dolios", "T1", "x"))
        assert "HEAD is 'main'" in msg
        assert not repo.claude_ran  # never ran Claude on base


def test_per_run_over_budget_flagged_but_completes():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo(cost=5.0)  # > per_run cap 2.0
        _, _, disp = make(tmp, repo, per_run=2.0)
        rec = disp.dispatch("dolios", "T1", "x")
        assert rec["over_run_budget"] is True
        assert rec["pr_url"]  # work exists; surfaced for human review


# --------------------------------------------------------------------------- #
# Chunk-mode (V1): deterministic branch, gh idempotency, atomic box flip
# --------------------------------------------------------------------------- #
PROPOSAL_BODY = """\
---
id: dolios/p1
status: approved
---

# Title

## Intervention

- [ ] **Chunk 1** — first
- [ ] **Chunk 2** — second
"""


def _write_proposal(tmp_root, repo_relpath, body=PROPOSAL_BODY):
    """Drop a proposal at <repo>/<relpath>. Returns (full_repo_path, full_md_path).
    Matches how the real allowlist + proposals/ layout looks."""
    repo = os.path.join(tmp_root, "repo")
    os.makedirs(os.path.join(repo, ".git"), exist_ok=True)
    md = os.path.join(repo, repo_relpath)
    os.makedirs(os.path.dirname(md), exist_ok=True)
    with open(md, "w") as fh:
        fh.write(body)
    return repo, md


class FakeRepoWithProposal(FakeRepo):
    """FakeRepo + a real on-disk proposal at proposals/dolios/p1.md so
    flip_chunk has something to edit."""

    def __init__(self, repo_path, *, gh_pr_list_response="[]",
                 gh_raises_on_create=False, **kw):
        super().__init__(**kw)
        self.repo_path = repo_path
        self.gh_pr_list_response = gh_pr_list_response
        self.gh_raises_on_create = gh_raises_on_create

    def gh(self, args, cwd):
        self.gh_calls.append(args)
        # Idempotency check uses `pr list --head <branch> ...`
        if args[:2] == ["pr", "list"]:
            return self.gh_pr_list_response
        if args[:2] == ["pr", "create"] and self.gh_raises_on_create:
            # Models the real-world failure modes: gh missing (FileNotFoundError
            # converted to GuardrailError by _real_gh), gh-auth bad, network out.
            raise d.GuardrailError("simulated gh pr create failure")
        return "https://github.com/dolas/dolios/pull/1"


def test_chunk_mode_uses_deterministic_branch_and_flips_the_box():
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, md = _write_proposal(tmp, "proposals/dolios/p1.md")
        repo = FakeRepoWithProposal(repo_path)
        # Build a config whose allowlist points at this fake repo
        ledger = os.path.join(tmp, "ledger.jsonl")
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=ledger))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1_700_000_000.0)
        disp = d.Dispatcher(cfg, runners)

        rec = disp.dispatch(
            "dolios", "dolios-p1-chunk-1", "do chunk 1",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        )
        # Deterministic branch — no timestamp suffix
        assert rec["branch"] == "auto/coder/dolios-p1-chunk-1"
        assert rec["chunk_flipped"] is True
        # Box flipped in the proposal markdown on disk
        with open(md) as fh:
            body = fh.read()
        assert "- [x] **Chunk 1**" in body
        assert "- [ ] **Chunk 2**" in body
        # PR was opened
        assert any(c[:2] == ["pr", "create"] for c in repo.gh_calls)


def test_chunk_mode_refuses_when_open_pr_already_exists():
    """If gh reports an OPEN PR on this chunk's branch, abort — chunk in flight."""
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, _ = _write_proposal(tmp, "proposals/dolios/p1.md")
        repo = FakeRepoWithProposal(
            repo_path,
            gh_pr_list_response=json.dumps([{
                "number": 42, "state": "OPEN", "url": "https://x/42",
            }]),
        )
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=os.path.join(tmp, "l.jsonl")))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1.0)
        disp = d.Dispatcher(cfg, runners)
        msg = _expect_guardrail(lambda: disp.dispatch(
            "dolios", "dolios-p1-chunk-1", "do chunk 1",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        ))
        assert "OPEN PR" in msg and "42" in msg
        assert not repo.claude_ran   # never ran a duplicate


def test_chunk_mode_refuses_when_merged_pr_already_exists():
    """A MERGED PR for this chunk's branch means the chunk is already done —
    the picker should have skipped it; refuse loudly."""
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, _ = _write_proposal(tmp, "proposals/dolios/p1.md")
        repo = FakeRepoWithProposal(
            repo_path,
            gh_pr_list_response=json.dumps([{
                "number": 7, "state": "MERGED", "url": "https://x/7",
            }]),
        )
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=os.path.join(tmp, "l.jsonl")))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1.0)
        disp = d.Dispatcher(cfg, runners)
        msg = _expect_guardrail(lambda: disp.dispatch(
            "dolios", "dolios-p1-chunk-1", "x",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        ))
        assert "MERGED" in msg
        assert not repo.claude_ran


def test_chunk_mode_prompt_warns_claude_off_the_proposal_file():
    """Regression for a real bug seen on first autonomous run: claude
    proactively flipped the chunk's own checkbox, then the dispatcher's
    flip_chunk collided with the already-`[x]` state and aborted. Fix is to
    wrap the chunk instructions with a preamble that names the proposal path
    as off-limits and tells claude the dispatcher handles state."""
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, _ = _write_proposal(tmp, "proposals/dolios/p1.md")
        repo = FakeRepoWithProposal(repo_path)
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=os.path.join(tmp, "l.jsonl")))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1.0)
        disp = d.Dispatcher(cfg, runners)
        disp.dispatch(
            "dolios", "task-1", "do the chunk work",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        )
        prompt = repo.last_claude_prompt
        # Original instructions preserved verbatim.
        assert "do the chunk work" in prompt
        # Proposal path is named as off-limits, with the right chunk index.
        assert "proposals/dolios/p1.md" in prompt
        assert "chunk 1" in prompt
        # Hard rules show up by their key terms.
        for phrase in ("Do NOT modify", "dispatcher", "checkbox", "scope"):
            assert phrase in prompt, f"missing: {phrase!r}"


def test_free_form_mode_leaves_prompt_untouched():
    """The chunk-mode preamble must not leak into free-form runs (legacy /
    ad-hoc dispatches)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo()
        _, _, disp = make(tmp, repo)
        disp.dispatch("dolios", "TASK-1", "fix the docstring on foo()")
        assert repo.last_claude_prompt == "fix the docstring on foo()"


def test_chunk_mode_no_changes_from_claude_aborts_before_flipping_the_box():
    """If claude makes zero changes (denied permissions, refused, errored),
    the dispatcher must NOT flip the chunk checkbox — would otherwise advance
    state on `main` without an implementation. Loud, no commit, no PR."""
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, md = _write_proposal(tmp, "proposals/dolios/p1.md")
        repo = FakeRepoWithProposal(repo_path, claude_changes=False)
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=os.path.join(tmp, "l.jsonl")))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1.0)
        disp = d.Dispatcher(cfg, runners)
        msg = _expect_guardrail(lambda: disp.dispatch(
            "dolios", "dolios-p1-chunk-1", "x",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        ))
        assert "no changes" in msg.lower()
        # claude WAS run (we discovered the no-changes case after, not before)
        assert repo.claude_ran
        # Box must NOT be flipped; commit must NOT exist.
        with open(md) as fh:
            body = fh.read()
        assert "- [ ] **Chunk 1**" in body
        assert not repo.committed and not repo.pushed


def test_chunk_mode_flip_failure_aborts_after_claude():
    """If the box can't be flipped (e.g. already checked), surface a guardrail
    error AFTER claude — we have no clean "undo" but at least we don't commit
    a half-done state."""
    body = PROPOSAL_BODY.replace("- [ ] **Chunk 1**", "- [x] **Chunk 1**")
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, _ = _write_proposal(tmp, "proposals/dolios/p1.md", body=body)
        repo = FakeRepoWithProposal(repo_path)
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=os.path.join(tmp, "l.jsonl")))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1.0)
        disp = d.Dispatcher(cfg, runners)
        msg = _expect_guardrail(lambda: disp.dispatch(
            "dolios", "dolios-p1-chunk-1", "x",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        ))
        assert "already checked" in msg
        # claude DID run (flip happens after) — that's the documented behavior;
        # the loud failure prevents the implementation commit from landing
        # without the state-change diff.
        assert repo.claude_ran


# --------------------------------------------------------------------------- #
# Partial-failure resilience: ledger persistence + HEAD cleanup
# --------------------------------------------------------------------------- #
def test_ledger_row_written_even_when_gh_pr_create_fails():
    """If gh raises post-push, the ledger still gets the row — cost is real
    and must be recorded for window accounting regardless of PR outcome."""
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, _ = _write_proposal(tmp, "proposals/dolios/p1.md")
        repo = FakeRepoWithProposal(repo_path, gh_raises_on_create=True)
        ledger = os.path.join(tmp, "l.jsonl")
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=ledger))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1.0)
        disp = d.Dispatcher(cfg, runners)
        _expect_guardrail(lambda: disp.dispatch(
            "dolios", "dolios-p1-chunk-1", "x",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        ))
        with open(ledger) as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        assert len(rows) == 1
        row = rows[0]
        assert row["committed"] is True
        assert row["chunk_flipped"] is True
        assert row["pr_url"] == ""        # gh failed → no URL
        assert row["cost_usd"] == 0.5     # claude's reported cost still recorded


def test_head_returned_to_base_after_chunk_mode_gh_failure():
    """The finally block's cleanup checkout returns HEAD to base on failure
    so the next tick's working-tree-clean precondition is met."""
    with tempfile.TemporaryDirectory() as tmp:
        repo_path, _ = _write_proposal(tmp, "proposals/dolios/p1.md")
        repo = FakeRepoWithProposal(repo_path, gh_raises_on_create=True)
        cfg = d.Config(allowlist={"dolios": repo_path}, base_branch="main",
                       branch_prefix="auto/coder",
                       budget=d.Budget(ledger_path=os.path.join(tmp, "l.jsonl")))
        runners = d.Runners(gate_decide=lambda: {"decision": "dispatch", "reason": "ok"},
                            git=repo.git, claude=repo.claude, gh=repo.gh,
                            now=lambda: 1.0)
        disp = d.Dispatcher(cfg, runners)
        _expect_guardrail(lambda: disp.dispatch(
            "dolios", "dolios-p1-chunk-1", "x",
            proposal_path="proposals/dolios/p1.md", chunk_index=1,
        ))
        # Tracked through git("checkout", base) in the cleanup
        assert repo.branch == "main"


# --------------------------------------------------------------------------- #
# Backwards compat: free-form (non-chunk) dispatches still work
# --------------------------------------------------------------------------- #
def test_no_changes_means_no_pr():
    with tempfile.TemporaryDirectory() as tmp:
        repo = FakeRepo(claude_changes=False)
        _, _, disp = make(tmp, repo)
        rec = disp.dispatch("dolios", "T1", "x")
        assert repo.claude_ran and not repo.committed and not repo.pushed
        assert rec["pr_url"] == "" and not repo.gh_calls


def test_real_gate_auto_refreshes_expired_token():
    """The cron path must ask the gate to refresh an expired OAuth token
    rather than fail closed forever (regression: 5-month stall)."""
    import sys
    import types

    calls = {}
    fake = types.ModuleType("usage_gate")

    def gather(**kwargs):
        calls.update(kwargs)
        return {"snap": True}

    fake.gather = gather
    fake.decide = lambda snap, **kw: {"decision": "dispatch", "reason": "ok"}
    saved = sys.modules.get("usage_gate")
    sys.modules["usage_gate"] = fake
    try:
        out = d._real_gate_decide(85.0, None)
    finally:
        if saved is None:
            sys.modules.pop("usage_gate", None)
        else:
            sys.modules["usage_gate"] = saved
    assert calls.get("auto_refresh") is True, calls
    assert out["decision"] == "dispatch"


# --------------------------------------------------------------------------- #
# Repair mode: against real git, since merge behaviour is the whole point
# --------------------------------------------------------------------------- #
def _sh(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout


def _repair_setup(tmp, claude, *, conflict=True, gate="dispatch"):
    """origin + checkout; branch auto/coder/x diverged from main on f.txt."""
    origin, repo = os.path.join(tmp, "origin.git"), os.path.join(tmp, "repo")
    _sh(tmp, "init", "-q", "--bare", "-b", "main", origin)
    _sh(tmp, "clone", "-q", origin, repo)
    _sh(repo, "config", "user.name", "t")
    _sh(repo, "config", "user.email", "t@t")

    def commit(name, text):
        with open(os.path.join(repo, name), "w") as fh:
            fh.write(text)
        _sh(repo, "add", "-A")
        _sh(repo, "commit", "-qm", name)

    _sh(repo, "checkout", "-q", "-B", "main")
    commit("f.txt", "base\n")
    _sh(repo, "push", "-q", "origin", "main")
    _sh(repo, "checkout", "-q", "-b", "auto/coder/x")
    commit("f.txt", "branch\n")
    _sh(repo, "push", "-q", "origin", "auto/coder/x")
    _sh(repo, "checkout", "-q", "main")
    commit("f.txt" if conflict else "g.txt", "main\n")
    _sh(repo, "push", "-q", "origin", "main")
    cfg = d.Config(allowlist={"dolios": repo},
                   budget=d.Budget(ledger_path=os.path.join(tmp, "l.jsonl")))
    disp = d.Dispatcher(cfg, d.Runners(
        gate_decide=lambda: {"decision": gate, "reason": "test"},
        git=d._real_git, claude=claude, gh=lambda a, c: "", now=lambda: 1.0))
    return disp, repo, origin


def _write(cwd, name, text):
    with open(os.path.join(cwd, name), "w") as fh:
        fh.write(text)


def test_repair_resolves_conflict_and_leaves_the_shared_checkout_alone():
    seen = {}

    def claude(prompt, cwd):
        seen.update(prompt=prompt, cwd=cwd)
        _write(cwd, "f.txt", "both\n")
        return {"total_cost_usd": 0.3}

    with tempfile.TemporaryDirectory() as tmp:
        disp, repo, origin = _repair_setup(tmp, claude)
        _write(repo, "f.txt", "someone's uncommitted edit\n")
        before = _sh(origin, "rev-parse", "auto/coder/x").strip()
        rec = disp.repair("dolios", "auto/coder/x", "fix the conflict")
        assert _sh(origin, "show", "auto/coder/x:f.txt") == "both\n"
        # Fast-forward of the old head (no force-push), with main merged in.
        _sh(origin, "merge-base", "--is-ancestor", before, "auto/coder/x")
        _sh(origin, "merge-base", "--is-ancestor", "main", "auto/coder/x")
        assert seen["cwd"] != repo and not os.path.exists(seen["cwd"])
        assert "f.txt" in seen["prompt"] and "fix the conflict" in seen["prompt"]
        with open(os.path.join(repo, "f.txt")) as fh:
            assert fh.read() == "someone's uncommitted edit\n"
        assert _sh(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
        assert len(_sh(repo, "worktree", "list").splitlines()) == 1
        assert rec["pushed"] and rec["cost_usd"] == 0.3
        with open(disp.cfg.budget.ledger_path) as fh:
            assert json.loads(fh.read())["cost_usd"] == 0.3


def test_repair_refuses_to_push_leftover_conflict_markers():
    with tempfile.TemporaryDirectory() as tmp:
        disp, repo, origin = _repair_setup(tmp, lambda p, c: {"total_cost_usd": 0.1})
        before = _sh(origin, "rev-parse", "auto/coder/x")
        assert "conflict" in _expect_guardrail(
            lambda: disp.repair("dolios", "auto/coder/x", "fix"))
        assert _sh(origin, "rev-parse", "auto/coder/x") == before
        assert len(_sh(repo, "worktree", "list").splitlines()) == 1


def test_repair_that_changes_nothing_is_an_error():
    with tempfile.TemporaryDirectory() as tmp:
        disp, repo, _ = _repair_setup(tmp, lambda p, c: {}, conflict=False)
        # Bring the branch up to date first, so the base merge is a no-op too.
        disp.repair("dolios", "auto/coder/x", "sync")
        assert "no changes" in _expect_guardrail(
            lambda: disp.repair("dolios", "auto/coder/x", "fix"))


def test_repair_honours_gate_and_only_touches_the_loops_own_branches():
    def never(p, c):
        raise AssertionError("claude must not run")

    with tempfile.TemporaryDirectory() as tmp:
        disp, *_ = _repair_setup(tmp, never, gate="hold")
        _expect_guardrail(lambda: disp.repair("dolios", "auto/coder/x", "fix"))
    with tempfile.TemporaryDirectory() as tmp:
        disp, *_ = _repair_setup(tmp, never)
        for branch in ("main", "feature/y", "auto/coder/../../main"):
            _expect_guardrail(lambda b=branch: disp.repair("dolios", b, "fix"))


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
    import sys
    sys.exit(_run_standalone())
