---
name: chunk-picker-reselects-chunks-with-open-prs
description: The chunk picker reads done-state from the proposal's checkboxes on main, so between a chunk-PR opening (with the checkbox flip inside it) and that PR merging, the picker keeps re-selecting the same chunk at every eligible tick — the dispatcher's idempotency check catches it, but each catch costs a full tick of serial loop time
metadata:
  type: feedback
---

# Chunk picker burns a tick per re-selection on every open-but-unmerged chunk PR

## The rule

While a chunk's PR is open but has not yet landed on `main`, the chunk
picker will re-select that same chunk at every eligible tick. The
dispatcher's `_check_chunk_idempotent` catches the collision and aborts
the dispatch before any claude work runs — so no duplicate work and no
dollar waste — but the tick is consumed. For a backlog with few
alternatives that tick is simply lost.

If a proposal has long PR latency (CI slow, auto-merge delayed, waiting
on a dependent fix), expect **one lost tick per chunk per
tick-interval** across the whole open-PR window. Over a 6-day open PR
that's ~1–2 wasted ticks per day in the usual dispatch window.

## Why

Reflect over 2026-12-23 → 2026-12-30: 22 `execute` ticks in the window,
**11 of them** ended with `dispatch_error: "chunk already has a OPEN PR
#N on branch '…'"`. The breakdown (same ledger entries show committed=true
and pr_url set — the chunks did ship):

| Chunk                                        | PR  | Re-selections | Open-PR span |
|----------------------------------------------|-----|---------------|--------------|
| coverage chunk-2 (adopt-coverage-measurement) | #66 | 3 | 2026-12-23 → ~2026-12-29 (6 days) |
| scorecard chunk-1 (adopt-openssf-scorecard)   | #67 | 3 | 2026-12-23 → ~2026-12-29 (6 days) |
| local-model chunk-1 (local-model-utilization) | #64 | 1 | 2026-12-23 → ~2026-12-25 |
| local-model chunk-2 (local-model-utilization) | #77 | 2 | 2026-12-26 → ~2026-12-28 |

Mechanism, traced in `services/coder/dispatch.py`:

- `_flip_proposal_chunk` runs *inside* the chunk's commit (line ~437),
  so the `[x]` flip ships in the PR, not in a separate commit onto
  `main`.
- The chunk picker reads completion state from the proposal file in
  the working tree, which `tick.py:217` has already synced to
  `origin/main`. The checkbox is still `[ ]` on `main` until the PR
  merges.
- The picker therefore selects the first `[ ]` chunk regardless of
  any open PR for it.
- The dispatcher's `_check_chunk_idempotent` (line 564) runs late in
  the dispatch path and errors out cleanly — no new branch, no claude
  call, no cost. But the tick's 30-minute slot is consumed; the next
  tick waits.

This is the direct chunk-pipeline analog of
[[0007-propose-coverage-only-counts-main-not-open-prs]], where the
*propose* picker ignores open propose-PRs and can dispatch a second
claude run on the same gap. The failure mode shapes differ:

- Propose pipeline: open-PR blindness → duplicate claude work (dollars).
- Chunk pipeline: open-PR blindness → wasted tick cycles (serial throughput).

Both share the same root cause: the picker's done-state oracle is
`main`'s working tree, which is deliberately decoupled from GitHub PR
state.

Scale this week: 11 wasted ticks ≈ 5.5 h of serial loop time that
could have gone to the backlog. Modest in absolute terms, but it
compounds with PR latency — a hypothetical week with one PR stuck
open the whole window would burn ~15–20 ticks on the same chunk.

Something that is NOT a factor here but was initially tempting to
blame: `over_run_budget`. Chunks 1 and 2 of local-model-utilization
*were* over-budget (correlated with the 7 `HEAD is not main`
sync-errors from [[0010-watchdog-alerts-dont-shorten-mttr-on-their-own]]),
but the open-PR re-selection pattern also fires for chunks that
shipped comfortably under budget (scorecard chunk-1 shipped for
$0.27). The predictor is **PR-merge latency**, not dispatch cost.

## How to apply

- **When drafting a proposal that could have long chunk-PR latency**
  (expected to need slow CI, external review, a dependent fix before
  auto-merge is safe), know that each tick of PR-open time costs one
  re-selection against that chunk. This is cheap in dollars but
  blocks the picker from doing *anything else* on that tick. If the
  proposal is one of several in backlog, re-selection is harmless;
  if it's the only eligible item, the loop idles.
- **When writing the next picker-improvement proposal**, the
  cheapest fix candidates in rough cost order:
  1. **Picker consults open PR state before selection.**
     `gh pr list --head <branch> --state open --json number` for the
     deterministic branch name of each candidate chunk. One extra gh
     call per candidate chunk. Skips open-PR chunks and moves to the
     next unchecked one. Strongest signal, slight cost per tick.
  2. **Picker consults the local ledger.**
     `.ledger.jsonl` already has every chunk dispatch. A chunk whose
     task_id has `committed: true, pr_url != ""` in the last N days
     AND has not been followed by the next chunk's ledger entry can
     be assumed in-flight. No network call; depends only on the
     ledger's accuracy.
  3. **Skip to the next proposal on first re-selection failure.**
     Weakest signal; still wastes one tick per PR per picker scan
     before the skip takes effect. Cheap but doesn't fully solve it.
  4. **Chunk flip lands in a separate main-commit after merge.**
     Big structural change — would force the dispatcher to merge+flip
     in two steps, invalidating a lot of existing idempotency reasoning.
     Not recommended.
- **When reviewing a propose-PR that adds a picker-shaped loop** to
  the fleet (future `/fix-flaky-tests` picker, remeasure-queue
  picker, anything that iterates over a list of pending items):
  check that the picker consults *GitHub state*, not just the
  working tree, before selecting each item. The fleet already has
  two pickers that demonstrate the blindness pattern (propose and
  chunk) — new pickers will inherit it by copy-paste unless the
  review catches it.
- **When reading a weekly tick-log summary**, counts like "N
  execute ticks" are not the same as "N chunks dispatched to
  claude". A better productivity count is executes minus
  dispatch_error entries. For the 2026-12-23 → 2026-12-30 window:
  22 executes, 11 of them errored on idempotency → 11 real
  dispatches.

## When NOT to apply this

- **Repos with low PR-merge latency.** If every PR auto-merges in
  ≤ 30 min, the open-PR window barely overlaps any tick and
  re-selection almost never fires. The rule is latency-dependent;
  on fast-merging repos it's near-free.
- **Picker backpressure that's actually a feature.** If a human has
  deliberately paused a PR (draft status, reviewers waiting, hold
  label), the picker continuing to wait on that proposal is arguably
  correct — the fleet shouldn't race ahead to the next chunk until
  the human has signed off. The right response then is to pause the
  proposal itself (e.g. flip `status: approved` → `status: on_hold`
  manually), not to teach the picker to skip.
- **Backlog has many eligible items.** When the picker has N > 1
  real candidates, re-selecting an open-PR chunk once and moving on
  next tick is cheap. The problem is specifically when open-PR
  chunks dominate the backlog tail or there's a small queue.

## Apply to

- The next picker-improvement proposal (likely filed under
  `ops.*` or as a general-fleet improvement). Fix 1 above is the
  smallest sufficient change; pair it with the ledger-based fix 2
  as a fallback when `gh` is unreachable.
- Any future chunk-pipeline change that touches
  `_check_chunk_idempotent` or the in-tree `[ ]` → `[x]` flip.
  Those two together are the root of this pattern; changing one
  without the other risks either silently dispatching duplicate
  chunk work or losing the in-flight collision guard.
- Reviewers of weekly reflect notes that cite "N executes" as a
  productivity metric: subtract dispatch_error entries first.
- Future proposals that estimate how much work the loop can do
  per day — the useful cadence number is "dispatches per day",
  not "ticks per day", and the two can diverge by 50 % when
  long-open chunk PRs dominate the week's backlog.

## Related

- [[0007-propose-coverage-only-counts-main-not-open-prs]] — direct
  cousin. Same root cause (picker reads from `main` only), different
  pipeline (propose vs chunk), different consequence (duplicate
  claude work vs wasted ticks). A unified fix at the picker layer
  would close both.
- [[0010-watchdog-alerts-dont-shorten-mttr-on-their-own]] — same
  "loop silently runs degraded" theme. 0010 covered the fault-hold
  tail; this covers the idle-tick tail. Both argue the same general
  point: the loop's "tick happened" counter is not the same as the
  loop's "useful work happened" counter.
- [[0004-ops-cutoff-resets-on-loop-code-merge]] and
  [[0009-propose-pr-memory-write-resets-ops-cutoff]] — they warn
  that `ops.ticks` is uninformative when the sample is small. This
  memory adds a third reason the sample can be biased:
  dispatch_error ticks look like "the loop ran" in the
  tick-count but did no useful work. When an `ops.*`-guarded
  proposal's window overlaps with a long-open sibling PR,
  some of its "ticks" may in fact be re-selections of the
  sibling chunk.
