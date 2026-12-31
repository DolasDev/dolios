# coder — orchestrator + picker + dispatcher

The supervisor cron only ever invokes the first module:

- **`tick.py`** — the **single-tick orchestrator**. What the cron actually
  runs each tick. Does preflight → tend open PRs → picker → switch on kind → invoke the right
  worker, mechanically. The 35B supervisor never composes a shell command —
  it just reports tick.py's JSON output. See `test_tick.py` (10 tests).
- **`backlog.py`**: the deterministic picker. It reads the audit history,
  `proposals/`, and `coder.yaml`'s allowlist, and emits the next task as
  structured JSON (`kind ∈ {audit, remeasure, decide, execute, propose,
  reflect, empty}`). `priority: high` proposals go first. Chunks whose PR is
  already open, for example one held for a human merge, are skipped so they
  can't stall the loop. See `test_backlog.py`.
- **`tender.py`**: looks after the loop's own open PRs before new work is
  picked (finish before starting). One action per tick, oldest PR first.
  Conflicts, red CI and requested changes get a **repair**; a green PR with no
  verdict since its last repair gets a **review**. Repairs run through
  `dispatch.py --repair-branch` in a scratch worktree, so the shared checkout
  isn't touched, and they never force-push. After 2 repairs, or 3 reviews
  without a verdict, it pages the human once and moves on. Counts live in
  `.dolios/tend-state.json`; delete a PR's entry to give it fresh attempts.
  Its `diagnose()` says why any open PR is waiting, whose move it is (`loop`,
  `human` or `ci`) and what to do next; the daily report prints that for every
  open PR. The owner is whoever can act with the loop as it is today, so
  Dependabot PRs and approved PRs with no merge queued are the human's for now.
  `testdata/stuck_prs.json` backtests it on 8 PRs that really got stuck.
  See `test_tender.py`.
- **`decider.py`**: autonomous proposal decisions (`kind=decide`). An
  independent claude session reads [`PRINCIPLES.md`](../../PRINCIPLES.md) and
  the proposal, then approves or abandons it and explains why in plain
  English, citing principles. See "Decisions and oversight" below.
- **`report.py`**: the daily Matrix progress report. It covers what the loop
  did and why, what needs a human, changes the loop made to how it steers
  itself, and problems. Deterministic; it quotes reasons from the tick log.
- **`dispatch.py`** — the guardrailed dispatcher. The picker (or a human)
  hands it a repo + task + instructions; it enforces every safety rule in
  code rather than trusting the model:

1. **Capacity gate** — won't start unless [`usage-gate`](../usage-gate/) says
   *dispatch*. Any gate failure (token expired, network) is treated as *hold*.
2. **Allowlist** — refuses any repo not listed in `coder.yaml`.
3. **Never the base branch** — branches off `base_branch`, asserts HEAD actually
   moved onto the work branch before running Claude Code. No path commits to base.
4. **Budget** — refuses to start if the rolling-window spend cap is already hit;
   flags a run whose cost exceeds the per-run cap.
5. **PR, never merge** — work lands as a pull request. There is no merge path.

```sh
cp services/coder/coder.example.yaml services/coder/coder.yaml   # then edit (git-ignored)
make coder-preflight     # gate + budget check only
make coder-test          # dispatcher guardrail tests (mocked git/claude/gh)
make backlog-next        # what would the next tick do? structured JSON
make backlog-test        # picker tests (no model, no network)
make chunks-test         # checkbox parser + flip_chunk tests
make tick                # run one tick end-to-end (what the cron does)
make tick-test           # orchestrator tests (subprocess-mocked)

# Ad-hoc dispatch (skips the picker — useful for testing one chunk):
python3 services/coder/dispatch.py \
  --repo dolios --task TASK-1 --instructions "Add a docstring to foo()"
```

## Two dispatch modes

**Free-form** (what the example above shows): branch name carries a timestamp
suffix so re-runs don't collide; no proposal mark-up touched.

**Chunk mode** (V1, the autonomous-coder's default once the cron is on):

```sh
python3 services/coder/dispatch.py \
  --repo dolios \
  --task dolios-2026-05-28-adopt-github-actions-ci-chunk-1 \
  --instructions "..." \
  --proposal-path proposals/dolios/2026-05-28-adopt-github-actions-ci.md \
  --chunk-index 1
```

In chunk mode:
- Branch name is **deterministic** (`auto/coder/<task_id>`, no timestamp), so
  a re-attempt while the PR is in flight collides loudly on `git checkout -b`.
- A `gh pr list --head <branch> --state all` precheck refuses if any OPEN or
  MERGED PR already exists for the branch — primary idempotency guard.
- **Before commit**, the proposal markdown's chunk `[ ]` is flipped to `[x]`
  via `chunks.flip_chunk`. The execution PR diff carries the implementation
  AND the chunk-done state change together, so a human reviewer sees both at
  once and merging the PR atomically advances proposal state on `main`.

## How it fits

```
hermes cron (--no-agent: no LLM in orchestration) → tick.py
   │
   ├─▶ dispatch.py --preflight-only          (capacity gate, pacing-aware)
   │
   ├─▶ tender.py                             (repair/review an open PR; ends the tick)
   │
   ├─▶ backlog.py --next                     (kind ∈ {audit, propose, empty})
   │        │
   │        ├─ "audit":  audit.py → appends a row to history.jsonl
   │        ├─ "propose": claude -p (research+template) → writes proposal MD
   │        └─ "empty":  report and exit
   │
   └─▶ dispatch.py (execute path — V1, when chunk-state lands)
              │
              ──gate──▶ usage-gate (per-window pacing)
              ──guard─▶ allowlist / branch / budget   (safety, in code)
              ▼
         claude -p … --output-format json     (the engineering)
              ▼
         branch → commit → push → gh pr create  (human reviews the PR)
              ▼
         .ledger.jsonl                         (run + cost history)
```

All effects go through injectable `Runners`, so guardrails are unit-tested with
fakes — no real git/claude/gh/network. See `test_dispatch.py` (9 tests).

## Work too long for a tick

Cron kills a tick after 25 minutes (`script_timeout_seconds` in the profile's
`config.yaml`), so hours-long work must not run inside one. A chunk marked
`(needs-bench)` waits for benchmark results. The picker emits `kind=job`, the
tick starts `services/localmodel/job.py` as a detached process, and later
ticks do other work until the results exist. If the job makes no progress in
3 starts, the tick pages the human once and stops trying.

## Decisions and oversight

Since 2026-12-22, **Claude decides proposals and the human oversees**.

1. Drafted proposals merge as `status: proposed`. On a later tick the picker
   emits `kind=decide`, and `decider.py` approves or abandons the proposal
   against `PRINCIPLES.md`. The decision lands as an auto-merging PR (made
   through the GitHub API, so the shared checkout isn't touched). The
   reasoning goes into the proposal's `Decision (autonomous decider, …)`
   note and the tick log.
2. Every execution PR still goes through the independent PR reviewer
   (`reviewer.py`) and CI.
3. **Protected paths**, a deliberately minimal set (see
   `reviewer.PROTECTED_PATH_PREFIXES`), still wait for a human merge. These
   are the gate, the dispatcher, the tick's merge decision, the reviewer, the
   watchdog and report, CI, and the container/cron plumbing. Everything
   that sets direction is unprotected: the picker, prompts, decider,
   auditor, `PRINCIPLES.md`, and the proposal process.
4. At 13:00 UTC (7am Central) the `dolios-daily-report` cron sends one
   Matrix message to `MATRIX_ALERT_ROOM` (`report.py`). It covers each
   decision with its reasoning and principles, the work each tick picked and
   why, reviewer verdicts, merges, every open PR with its cause and next step,
   changes to the steering files, and problems.

**Human override.** Reply in the same room. The hermes chat agent runs
`approvals.py decide`:

| Reply | Effect |
|---|---|
| `abandon <name>` | PR flipping `status: abandoned`. Works on `proposed` *and* `approved`, so it's also the veto for an autonomous approval |
| `park <name>` | The decider leaves a `proposed` proposal alone; it stays `proposed`, so its gap stays covered |
| `approve <name>` | Approve a pending proposal yourself, ahead of the decider |
| anything else | The hermes chat agent discusses it |

`<name>` is any unique substring of the slug. `approvals.py decide` doesn't
trust the chat model: it re-reads the room and needs a message **from a
`MATRIX_ALLOWED_USERS` account**, under 30 minutes old and not used for an
earlier decision, that literally says `<verb> <name>`. Local state (`parked`,
used event ids) lives in `.dolios/approvals-state.json`.

```sh
python3 services/coder/report.py --dry-run          # preview today's report
python3 services/coder/approvals.py list
```

## Status (ROADMAP Phase 3)

- ✅ Dispatcher + guardrails + tests (`dispatch.py`).
- ✅ Per-window pacing in the gate (`usage-gate/`).
- ✅ Deterministic auditor + proposal scaffolding (`auditor/` + `proposals/`).
- ✅ Deterministic picker — all five kinds (`backlog.py`):
  audit / remeasure / execute / propose / empty.
- ✅ Chunk-mode dispatch (`dispatch.py` + `chunks.py`): atomic box-flip,
  deterministic branch, gh-based idempotency precheck.
- ⏳ **Token refresh** in usage-gate — until done, an expired token makes the
  gate *hold* (fail closed), so the loop pauses rather than acting on a dead token.
- ⏳ **Remeasure execution** — picker emits `kind: remeasure` with a
  `command_audit` field, but the supervisor's prompt still composes the
  Outcome-PR claude dispatch by hand. A dedicated `remeasure.py` helper that
  takes a proposal id and produces the Outcome PR end-to-end would close
  this loop completely.
- ⏳ **Host run** — needs an allowlisted repo to actually live at the
  configured path; the `autonomous-coder` cron stays disabled (and
  `approvals: manual`) until validated.
