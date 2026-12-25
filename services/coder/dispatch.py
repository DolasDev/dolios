#!/usr/bin/env python3
"""Guardrailed dispatcher for the autonomous-coder employee.

The local model (the supervisor) decides *which* task and repo to work on. This
module decides *how* — and enforces every safety rule in code, never trusting
the model to honor them:

  1. Capacity gate — refuse to start unless the spare-capacity gate says
     "dispatch" (see ../usage-gate).
  2. Allowlist — refuse any repo not explicitly permitted in the config.
  3. Never touch the base branch — all work happens on a fresh work branch;
     the dispatcher asserts HEAD has actually moved off base before running.
  4. Budget — refuse to start if the rolling-window spend cap is already hit;
     flag a run whose cost exceeds the per-run cap.
  5. PR, never merge — work lands as a pull request for human review. This
     module has no code path that merges.

All external effects go through injectable `Runners` so the guardrail logic is
unit-tested with fakes (no real git/claude/gh/network). See test_dispatch.py.

CLI:
    python3 dispatch.py --repo dolios --task TASK-1 --instructions "…"
    python3 dispatch.py --config services/coder/coder.yaml --repo … --task … --instructions …
    python3 dispatch.py --preflight-only      # just run the gate + budget checks
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))

# Runtime state the fleet writes into the dolios checkout itself (audit ticks
# append to `.dolios/metrics/<repo>/history.jsonl`). When the coder targets
# dolios, these would otherwise dirty the tree and block every dispatch. Dirty
# files under these prefixes don't block a run, and are left OUT of the work
# commit unless the run itself changed them (remeasure legitimately does).
EXEMPT_DIRTY_PREFIXES = (".dolios/metrics/",)


def _porcelain_paths(status: str) -> list[str]:
    """Paths from `git status --porcelain` output (rename → new path)."""
    paths = []
    for line in status.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].split(" -> ")[-1].strip().strip('"')
        paths.append(path)
    return paths


def _is_exempt(path: str) -> bool:
    return path.startswith(EXEMPT_DIRTY_PREFIXES)


def _file_digest(repo_path: str, rel: str) -> str | None:
    try:
        with open(os.path.join(repo_path, rel), "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _has_conflict_markers(root: str, rel: str) -> bool:
    try:
        with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as fh:
            return any(ln.startswith(("<<<<<<< ", ">>>>>>> ")) for ln in fh)
    except OSError:
        return False  # resolved by deleting the file


class GuardrailError(RuntimeError):
    """A safety rule was violated, or a precondition failed. Dispatch aborts."""


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
@dataclass
class Budget:
    max_cost_usd_per_run: float = 2.0
    max_cost_usd_per_5h: float = 10.0
    ledger_path: str = os.path.join(HERE, ".ledger.jsonl")


@dataclass
class Config:
    allowlist: dict[str, str]
    base_branch: str = "main"
    branch_prefix: str = "auto/coder"
    budget: Budget = field(default_factory=Budget)
    gate_max_utilization: float = 85.0
    # Per-window pacing config (see services/usage-gate/usage_gate.decide).
    # When set, the dispatcher uses pacing — that's the nightly catch-up model.
    # `None` falls back to the flat `gate_max_utilization` threshold.
    gate_windows: dict | None = None

    @classmethod
    def load(cls, path: str) -> Config:
        try:
            import yaml
        except ImportError as exc:  # pragma: no cover
            raise GuardrailError("pyyaml is required to load coder config") from exc
        import re as _re
        with open(path) as fh:
            text = fh.read()
        # Expand ${VAR} references against the environment so one coder.yaml
        # works on host (REPOS_ROOT=$HOME/repos) and inside the container
        # (REPOS_ROOT=/opt/data/repos). Missing variables are left literal so
        # typos don't paper over as empty strings.
        text = _re.sub(
            r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}",
            lambda m: os.environ.get(m.group(1), m.group(0)),
            text,
        )
        raw = yaml.safe_load(text) or {}
        b = raw.get("budget", {})
        # ledger path is relative to the config file's repo root when relative
        ledger = b.get("ledger_path", Budget.ledger_path)
        if not os.path.isabs(ledger):
            ledger = os.path.abspath(ledger)
        gate_raw = raw.get("gate", {}) or {}
        return cls(
            allowlist=raw.get("allowlist", {}) or {},
            base_branch=raw.get("base_branch", "main"),
            branch_prefix=raw.get("branch_prefix", "auto/coder"),
            budget=Budget(
                max_cost_usd_per_run=float(b.get("max_cost_usd_per_run", 2.0)),
                max_cost_usd_per_5h=float(b.get("max_cost_usd_per_5h", 10.0)),
                ledger_path=ledger,
            ),
            gate_max_utilization=float(gate_raw.get("max_utilization", 85.0)),
            gate_windows=gate_raw.get("windows"),
        )


# --------------------------------------------------------------------------- #
# Runners — every side effect, injectable for tests
# --------------------------------------------------------------------------- #
@dataclass
class Runners:
    gate_decide: Callable[[], dict]
    git: Callable[[list, str], str]
    claude: Callable[[str, str], dict]
    gh: Callable[[list, str], str]
    now: Callable[[], float] = time.time


def _real_git(args: list, cwd: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _real_claude(instructions: str, cwd: str) -> dict:
    """Headless Claude Code with write/edit permissions granted.

    `--dangerously-skip-permissions` is appropriate here because the dispatcher
    bounds the work in code: branch off main (never base), allowlisted repo,
    PR-not-merge. Without this flag, claude in headless `-p` mode refuses to
    write files — the dispatcher would silently produce a no-op commit, and
    in chunk mode that's catastrophic (would flip the checkbox without doing
    the work). See _check_claude_made_changes guardrail too.
    """
    out = subprocess.run(
        ["claude", "-p", instructions, "--output-format", "json",
         "--dangerously-skip-permissions"],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)


def _real_gh(args: list, cwd: str) -> str:
    """gh CLI runner. Converts FileNotFoundError (gh not installed) into a
    GuardrailError so callers see a clean message instead of a Python
    traceback. The dispatcher's try/finally then still appends the ledger row
    and resets HEAD on the way out."""
    try:
        return subprocess.run(
            ["gh", *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()
    except FileNotFoundError as exc:
        raise GuardrailError(
            "gh CLI not on PATH — install it (https://cli.github.com) and "
            "set GH_TOKEN before retrying."
        ) from exc


def _real_gate_decide(max_utilization: float, windows: dict | None) -> dict:
    """Call the spare-capacity gate. Any failure is treated as 'hold' (fail closed).

    Prefers per-window pacing when `windows` is configured (the nightly
    catch-up model); falls back to the flat `max_utilization` threshold.

    `auto_refresh=True` is required: the dispatcher runs unattended from cron,
    and the OAuth access token lives ~8h. Without it the gate fails closed on
    every tick once the token lapses, and nothing in the cron path ever runs
    `claude` to refresh it (this stalled the coder 2026-06-10 → 2026-11-14).
    """
    sys.path.insert(0, os.path.join(HERE, "..", "usage-gate"))
    try:
        import usage_gate
        snapshot = usage_gate.gather(enrich=False, auto_refresh=True)
        return usage_gate.decide(snapshot, max_utilization=max_utilization,
                                 windows=windows)
    except Exception as exc:  # gate unreachable / token expired → do not dispatch
        return {"decision": "hold", "reason": f"gate check failed: {exc}"}


def default_runners(config: Config) -> Runners:
    return Runners(
        gate_decide=lambda: _real_gate_decide(
            config.gate_max_utilization, config.gate_windows
        ),
        git=_real_git,
        claude=_real_claude,
        gh=_real_gh,
    )


# --------------------------------------------------------------------------- #
# Dispatcher
# --------------------------------------------------------------------------- #
class Dispatcher:
    def __init__(self, config: Config, runners: Runners):
        self.cfg = config
        self.r = runners

    # -- guardrail helpers ------------------------------------------------- #
    def _git(self, repo_path: str):
        return lambda *args: self.r.git(list(args), repo_path)

    def _window_cost(self, window_s: float) -> float:
        path = self.cfg.budget.ledger_path
        if not os.path.exists(path):
            return 0.0
        cutoff = self.r.now() - window_s
        total = 0.0
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("ts", 0) >= cutoff:
                    total += float(rec.get("cost_usd", 0.0))
        return total

    def _append_ledger(self, record: dict) -> None:
        path = self.cfg.budget.ledger_path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a") as fh:
            fh.write(json.dumps(record) + "\n")

    def preflight(self) -> dict:
        """Gate + budget checks only. Raises GuardrailError to abort."""
        decision = self.r.gate_decide()
        if decision.get("decision") != "dispatch":
            raise GuardrailError(f"capacity gate holds: {decision.get('reason')}")
        spent = self._window_cost(5 * 3600)
        cap = self.cfg.budget.max_cost_usd_per_5h
        if spent >= cap:
            raise GuardrailError(f"5h budget exhausted: ${spent:.2f} >= ${cap:.2f}")
        return {"gate": decision, "spent_5h": spent, "budget_5h": cap}

    def _resolve_repo(self, name: str) -> str:
        path = self.cfg.allowlist.get(name)
        if not path:
            raise GuardrailError(
                f"repo '{name}' is not in the allowlist {sorted(self.cfg.allowlist)}"
            )
        if not os.path.isdir(os.path.join(path, ".git")):
            raise GuardrailError(f"repo '{name}' path is not a git checkout: {path}")
        return path

    # -- the dispatch ------------------------------------------------------ #
    def dispatch(
        self,
        repo_name: str,
        task_id: str,
        instructions: str,
        *,
        proposal_path: str | None = None,
        chunk_index: int | None = None,
    ) -> dict:
        """Run one chunk of work.

        Two modes:

        - **Free-form** (`proposal_path=None`): the historical mode. Branch
          name carries a timestamp suffix so re-runs don't collide; no
          checkbox is flipped; no idempotency check against gh.

        - **Chunk mode** (`proposal_path` + `chunk_index` both set): the V1
          autonomous mode. Branch name is **deterministic** —
          `<branch_prefix>/<task_id>` with no timestamp — so an attempt to
          re-dispatch the same chunk while one is in-flight collides loudly.
          Before claude runs, we also query `gh pr list --head <branch>` and
          refuse if any open/merged PR already exists. **Before commit**, the
          proposal markdown's chunk `[ ]` is flipped to `[x]` so the execution
          PR diff carries both the implementation and the chunk-done state
          change atomically.
        """
        self.preflight()
        repo_path = self._resolve_repo(repo_name)
        git = self._git(repo_path)

        # Precondition: clean tree, so we never entangle the coder's work with
        # pre-existing uncommitted changes. Fleet runtime state under
        # EXEMPT_DIRTY_PREFIXES is tolerated; we snapshot it so it can be kept
        # out of the commit unless this run changes it.
        def status_paths() -> list[str]:
            return _porcelain_paths(
                git("status", "--porcelain", "--untracked-files=all"))

        pre_paths = status_paths()
        blocking = [p for p in pre_paths if not _is_exempt(p)]
        if blocking:
            raise GuardrailError(
                f"working tree is not clean; refusing to start: {blocking[:10]}")
        pre_exempt = {p: _file_digest(repo_path, p) for p in pre_paths}

        def changed_paths() -> list[str]:
            """Dirty paths attributable to this run (excludes untouched
            pre-existing exempt state)."""
            return [p for p in status_paths()
                    if p not in pre_exempt
                    or _file_digest(repo_path, p) != pre_exempt[p]]

        base = self.cfg.base_branch
        chunk_mode = proposal_path is not None and chunk_index is not None
        if chunk_mode:
            # Deterministic name = idempotency on collision.
            branch = f"{self.cfg.branch_prefix}/{task_id}"
            self._check_chunk_idempotent(branch, repo_path)
        else:
            ts = datetime.datetime.fromtimestamp(self.r.now()).strftime("%Y%m%d-%H%M%S")
            branch = f"{self.cfg.branch_prefix}/{task_id}-{ts}"

        # Sync target's base to origin/<base> BEFORE branching off it —
        # never branch from a stale base, or we'll re-propose already-merged
        # work (ops.duplicate_pr_tasks). If HEAD isn't on base, swap first;
        # the clean-tree check already ran, so this is safe.
        try:
            head = git("rev-parse", "--abbrev-ref", "HEAD").strip()
            if head != base:
                git("checkout", base)
            git("fetch", "origin", base)
            git("merge", "--ff-only", f"origin/{base}")
        except subprocess.CalledProcessError as exc:
            stderr = (getattr(exc, "stderr", "") or "").strip()
            raise GuardrailError(
                f"failed to sync {base} from origin before branching: {stderr}"
            ) from exc

        # Branch OFF base; we never commit onto base itself.
        git("checkout", "-b", branch, base)

        # GUARDRAIL: confirm we actually moved off the base branch.
        head = git("rev-parse", "--abbrev-ref", "HEAD").strip()
        if head == base or head != branch:
            raise GuardrailError(
                f"refusing to run: HEAD is '{head}', expected work branch '{branch}'"
            )

        # --- begin work block -------------------------------------------- #
        # Everything below is in try/finally so that:
        #   (1) the ledger row is appended even if the work raises mid-flight
        #       (cost from claude must be recorded even when push or gh fails);
        #   (2) HEAD is best-effort returned to `base` so the next tick's
        #       working-tree-clean precondition is met without manual cleanup.
        result: dict | None = None
        cost = 0.0
        over_run_budget = False
        chunk_flipped = False
        committed = False
        pr_url = ""
        try:
            # In chunk mode, wrap the chunk instructions with a preamble so
            # claude knows the dispatcher rules — without it, claude often
            # flips the chunk's own checkbox proactively (helpful but breaks
            # the atomic "implementation + flip in one diff" invariant) and
            # the dispatcher's flip_chunk then aborts with "already checked".
            if chunk_mode:
                claude_prompt = (
                    f"You are executing chunk {chunk_index} of an autonomous-coder "
                    f"proposal at `{proposal_path}`.\n\n"
                    f"Hard rules for chunk mode (the dispatcher will refuse "
                    f"the work if you violate any of these):\n"
                    f"- Do NOT modify `{proposal_path}` — not the frontmatter, "
                    f"not the Intervention checkboxes, not the Outcome. The "
                    f"dispatcher flips the chunk-{chunk_index} checkbox itself "
                    f"in the same commit; if you flip it too, that collision "
                    f"is detected and the run aborts.\n"
                    f"- Stay strictly inside chunk {chunk_index}'s scope. Do "
                    f"not implement future chunks.\n"
                    f"- Do not run git or commit. The dispatcher handles "
                    f"version control.\n\n"
                    f"{instructions}"
                )
            else:
                claude_prompt = instructions
            # Hand the actual engineering to Claude Code, inside the work branch.
            result = self.r.claude(claude_prompt, repo_path)
            cost = float(result.get("total_cost_usd", 0.0))
            over_run_budget = cost > self.cfg.budget.max_cost_usd_per_run

            # Chunk mode: flip the proposal's checkbox so the same commit
            # carries both the work AND the chunk-done state change.
            # GUARDRAIL: refuse to flip if claude made no changes — would
            # otherwise land a commit that marks the chunk "done" without any
            # implementation. The flip itself counts as a tree change, so we
            # have to check BEFORE.
            if chunk_mode:
                if not changed_paths():
                    raise GuardrailError(
                        "claude made no changes in chunk mode — refusing to "
                        f"flip the chunk-{chunk_index} checkbox (claude "
                        f"is_error={result.get('is_error')}, cost_usd={cost}). "
                        "Did claude lack write permissions, or refuse the work?"
                    )
                self._flip_proposal_chunk(repo_path, proposal_path, chunk_index)
                chunk_flipped = True

            # Commit whatever Claude Code changed (on the work branch only).
            run_changes = changed_paths()
            git("add", "-A")
            # Un-stage pre-existing exempt state this run didn't touch.
            for p in pre_exempt:
                if p not in run_changes:
                    git("reset", "-q", "--", p)
            committed = bool(run_changes)
            if committed:
                commit_msg = f"auto-coder: {task_id}"
                if chunk_mode:
                    commit_msg += (f"\n\nChunk {chunk_index} of {proposal_path}; "
                                   "box flipped in this commit.")
                git("commit", "-m", commit_msg)
                git("push", "-u", "origin", branch)
                pr_url = self.r.gh(
                    ["pr", "create", "--base", base, "--head", branch,
                     "--title", f"auto-coder: {task_id}",
                     "--body", (instructions[:1000] or task_id)],
                    repo_path,
                )
        finally:
            record = {
                "ts": self.r.now(),
                "iso": datetime.datetime.fromtimestamp(self.r.now()).isoformat(),
                "repo": repo_name,
                "task_id": task_id,
                "branch": branch,
                "cost_usd": cost,
                "over_run_budget": over_run_budget,
                "committed": committed,
                "pr_url": pr_url,
                "is_error": bool(result.get("is_error")) if result else None,
                "proposal_path": proposal_path,
                "chunk_index": chunk_index,
                "chunk_flipped": chunk_flipped,
            }
            self._append_ledger(record)
            # Best-effort HEAD reset. Skip the checkout when the tree has
            # non-exempt dirt (would fail noisily) — uncommitted state is
            # rare, and the operator can review/discard it manually. Exempt
            # runtime state rides along (the work commit didn't touch it).
            try:
                left = _porcelain_paths(self.r.git(
                    ["status", "--porcelain", "--untracked-files=all"], repo_path))
                if not [p for p in left if not _is_exempt(p)]:
                    self.r.git(["checkout", base], repo_path)
            except Exception:
                pass  # don't double-fault during cleanup
        return record

    # -- repair ------------------------------------------------------------ #
    def repair(self, repo_name: str, branch: str, instructions: str) -> dict:
        """Merge base into one of the loop's open PR branches, let claude fix
        what's wrong, and push (never force).

        Works in a scratch worktree on a detached HEAD, so the shared checkout
        is untouched and a tick killed mid-repair can't block the next one.
        """
        self.preflight()
        repo_path = self._resolve_repo(repo_name)
        base = self.cfg.base_branch
        if (not branch.startswith(self.cfg.branch_prefix + "/") or ".." in branch
                or not re.fullmatch(r"[\w./-]+", branch)):
            raise GuardrailError(f"refusing to repair '{branch}': not a "
                                 f"{self.cfg.branch_prefix}/ branch")

        parent = tempfile.mkdtemp(prefix="dolios-repair-")
        tree = os.path.join(parent, "tree")
        cost, pushed = 0.0, False
        git = self._git(tree)
        try:
            self.r.git(["fetch", "origin", base, branch], repo_path)
            self.r.git(["worktree", "add", "--detach", tree, f"origin/{branch}"],
                       repo_path)
            start = git("rev-parse", "HEAD").strip()
            conflicted: list[str] = []
            try:
                git("merge", "--no-edit", f"origin/{base}")
            except subprocess.CalledProcessError:
                conflicted = git("diff", "--name-only", "--diff-filter=U").split("\n")
                conflicted = [p for p in conflicted if p]
                if not conflicted:
                    raise
            merge_note = (
                f"`{base}` has been merged into this checkout and left conflict "
                f"markers in: {', '.join(conflicted)}. Resolve them, keeping the "
                f"intent of both sides." if conflicted
                else f"`{base}` is already merged into this checkout, cleanly.")
            result = self.r.claude(
                f"{instructions}\n\n# State of the checkout\n\n{merge_note}\n\n"
                f"Do not commit, push, or switch branches; the dispatcher does "
                f"that.", tree)
            cost = float(result.get("total_cost_usd", 0.0))

            left = [p for p in conflicted if _has_conflict_markers(tree, p)]
            if left:
                raise GuardrailError(f"unresolved conflict markers in {left}")
            git("add", "-A")
            if conflicted or git("status", "--porcelain").strip():
                git("commit", "-m", f"auto-coder: repair {branch}")
            if git("rev-parse", "HEAD").strip() == start:
                raise GuardrailError("repair made no changes")
            git("push", "origin", f"HEAD:refs/heads/{branch}")
            pushed = True
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()[-300:]
            raise GuardrailError(f"repair of '{branch}' failed: {detail}") from exc
        finally:
            record = {
                "ts": self.r.now(),
                "iso": datetime.datetime.fromtimestamp(self.r.now()).isoformat(),
                "repo": repo_name, "task_id": f"repair:{branch}",
                "branch": branch, "cost_usd": cost, "pushed": pushed,
            }
            self._append_ledger(record)
            try:
                self.r.git(["worktree", "remove", "--force", tree], repo_path)
            except Exception:
                pass  # scratch dir; don't mask the real error
            shutil.rmtree(parent, ignore_errors=True)
        return record

    # -- chunk-mode helpers ----------------------------------------------- #
    def _check_chunk_idempotent(self, branch: str, repo_path: str) -> None:
        """Refuse if a PR already exists for this chunk's deterministic branch.

        For V1 the canonical "is this chunk in flight or already merged?"
        signal is `gh pr list --head <branch> --state all`. A gh failure is
        non-fatal — the subsequent `git checkout -b <branch>` will fail on
        local-branch collision regardless, which is the secondary guard.
        """
        try:
            raw = self.r.gh(
                ["pr", "list", "--head", branch, "--state", "all",
                 "--json", "number,state,url"],
                repo_path,
            )
        except Exception:
            return  # gh unreachable / not auth'd — fall through to local guard
        try:
            prs = json.loads(raw) if raw else []
        except (TypeError, json.JSONDecodeError):
            return
        for pr in prs or []:
            if pr.get("state") in ("OPEN", "MERGED"):
                raise GuardrailError(
                    f"chunk already has a {pr['state']} PR #{pr['number']} "
                    f"on branch '{branch}': {pr.get('url')}"
                )

    def _flip_proposal_chunk(self, repo_path: str, proposal_path: str,
                              chunk_index: int) -> None:
        """Apply `chunks.flip_chunk` to the proposal markdown on the work
        branch's tree. Raises GuardrailError on any failure; we'd rather abort
        a chunk than land an implementation without the state-change diff."""
        # The chunks module lives next to dispatch.py; import lazily so the
        # picker-free mode doesn't depend on it.
        sys.path.insert(0, HERE)
        try:
            import chunks as ch
        except ImportError as exc:
            raise GuardrailError(f"cannot import chunks module: {exc}") from exc

        full = os.path.join(repo_path, proposal_path)
        if not os.path.isfile(full):
            raise GuardrailError(f"proposal not found: {full}")
        text = open(full).read()
        try:
            new_text = ch.flip_chunk(text, chunk_index)
        except ValueError as exc:
            raise GuardrailError(f"checkbox flip failed: {exc}") from exc
        with open(full, "w") as fh:
            fh.write(new_text)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Guardrailed autonomous-coder dispatcher.")
    ap.add_argument("--config", default=os.path.join(HERE, "coder.yaml"))
    ap.add_argument("--repo")
    ap.add_argument("--task")
    ap.add_argument("--instructions")
    ap.add_argument("--preflight-only", action="store_true")
    ap.add_argument("--proposal-path",
                    help="enable chunk-mode: relative path to the proposal markdown")
    ap.add_argument("--repair-branch",
                    help="repair this open PR branch instead of starting new work")
    ap.add_argument("--chunk-index", type=int,
                    help="enable chunk-mode: 1-based index of the chunk this run lands")
    args = ap.parse_args(argv)

    if not os.path.exists(args.config):
        print(json.dumps({"ok": False, "error": f"no config at {args.config} "
                          "(copy coder.example.yaml → coder.yaml)"}, indent=2))
        return 2

    config = Config.load(args.config)
    disp = Dispatcher(config, default_runners(config))

    try:
        if args.preflight_only:
            print(json.dumps({"ok": True, **disp.preflight()}, indent=2, default=str))
            return 0
        if args.repair_branch:
            if not (args.repo and args.instructions):
                raise GuardrailError("--repair-branch needs --repo and --instructions")
            record = disp.repair(args.repo, args.repair_branch, args.instructions)
            print(json.dumps({"ok": True, "record": record}, indent=2, default=str))
            return 0
        if not (args.repo and args.task and args.instructions):
            raise GuardrailError("--repo, --task and --instructions are required")
        # Chunk mode requires both flags or neither.
        if (args.proposal_path is None) ^ (args.chunk_index is None):
            raise GuardrailError(
                "chunk mode requires both --proposal-path and --chunk-index"
            )
        record = disp.dispatch(
            args.repo, args.task, args.instructions,
            proposal_path=args.proposal_path,
            chunk_index=args.chunk_index,
        )
        print(json.dumps({"ok": True, "record": record}, indent=2, default=str))
        return 0
    except GuardrailError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
