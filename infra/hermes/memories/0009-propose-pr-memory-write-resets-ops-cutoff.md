---
name: propose-pr-memory-write-resets-ops-cutoff
description: Any propose-mode PR that writes a memory file under infra/hermes/memories/ resets ops.code_cutoff — even when the proposal's chunks don't touch OPS_CODE_PATHS — so first-remeasure ops.* guards read as uninformatively empty by construction
metadata:
  type: feedback
---

# Propose-mode PRs reset `ops.code_cutoff` when they write a memory file

## The rule

If a proposal's propose-PR writes a file under
`infra/hermes/memories/NNNN-*.md` (the usual pattern — most auto-coder
propose dispatches do), then **`ops.code_cutoff` resets at the propose-PR
merge time, not at any later chunk merge**. Any `ops.*` metric in the
proposal's `metrics:` list will be computed over the window from that
propose-PR merge forward — which at first-remeasure is typically just
hours. The guard then reads as uninformatively empty by construction,
regardless of what the chunks did.

## Why

`services/auditor/audit.py:_compute_ops` sets `since = max(now -
OPS_LOOKBACK_DAYS * 86400, code_cutoff)` where `code_cutoff` is the ctime
of the latest commit touching `OPS_CODE_PATHS = ("services/coder",
"services/usage-gate", "infra/hermes", "employees")`. The propose
dispatcher writes memory files under `infra/hermes/memories/`, so **the
propose PR itself** satisfies the cutoff condition. The chunk's path
choice is irrelevant.

Caught during remeasure of
`proposals/dolios/2026-12-23-codeowners-gap-requires-multi-author.md`
on 2026-12-23. The Measurement plan reasoned carefully about the chunk
("chunk edits `services/auditor/`, which is NOT in `OPS_CODE_PATHS`,
so `ops.code_cutoff` does NOT reset") — true of the chunk, but the
propose PR (#70, commit `96f1367`) had already written
`infra/hermes/memories/0008-auditor-side-fix-for-rejected-gaps.md`
hours earlier. PRE row showed `ops.ticks: 12`; POST row showed
`ops.ticks: 2` and `code_cutoff: 2026-12-23T09:06:55Z` (= the
propose-PR merge time). The `ops.duplicate_pr_tasks == []` guard then
read as "no data" rather than "no duplicates" — exactly the failure
mode memory [[0004-ops-cutoff-resets-on-loop-code-merge]] called out,
but routed through a different commit than that memory anticipated.

## How to apply

- **When writing an `ops.*`-guarded proposal**, assume `ops.code_cutoff`
  WILL reset at the propose-PR merge time, UNLESS the propose
  dispatcher is explicitly told to skip the memory write. Default
  assumption: first-remeasure `ops.*` guard is trivially empty and
  *must* be reported `inconclusive`, with a planned weekly-audit
  follow-up to actually read the signal. Memory 0004's
  inconclusive-floor pattern remains correct; this memory just points
  out that the floor is virtually always hit on the first remeasure,
  not sometimes.
- **When deciding whether to write a memory in a propose dispatch**,
  know that doing so costs a 14-day `ops.*` window on any proposal
  that lists an `ops.*` metric. Weigh the memory's value against
  that. For proposals with no `ops.*` metrics, memory writes are free.
- **When reading a remeasure Outcome** for an `ops.*`-guarded proposal
  whose propose-PR wrote a memory: treat the POST row's `ops.ticks`
  as a near-zero sample. `duplicate_pr_tasks == []` and
  `repeated_failures == []` are no-information defaults, not
  evidence of correctness.
- **Possible fixes** (for a future proposal, not this one):
  1. **Delayed remeasure.** Teach the remeasure dispatcher to defer
     the audit run until `ops.ticks` (computed against the proposal's
     latest OPS_CODE_PATHS-touching commit) reaches some minimum,
     e.g. 5. This is memory 0004's "option 2" applied one layer up.
  2. **Exclude `infra/hermes/memories/` from `OPS_CODE_PATHS`.**
     Memory files are notes, not loop code — they can't by themselves
     change loop behaviour. Narrowing `OPS_CODE_PATHS` to the paths
     whose contents are actually *executed by the loop*
     (`services/coder/*.py`, `services/usage-gate/*.py`,
     `infra/hermes/**` minus `memories/`, `employees/`) keeps the
     "fixes that change behaviour reset the window" guarantee without
     the memory-write side effect. Needs care around what else lives
     under `infra/hermes/`.
  3. **Don't write memory in propose mode.** Move memory writes to
     remeasure mode only. Simpler but loses the "lesson learned during
     proposal drafting" origin of several existing memories.

## Apply to

- **The next `ops.*`-guarded proposal.** The Measurement plan should
  pre-register that the first-remeasure guard reading will be
  inconclusive by construction, and the proposal should defer the
  real guard check to the next regular weekly audit. If that
  deferral mechanism doesn't exist yet, the proposal is implicitly
  betting on manual follow-up.
- **Any future memory 0004-style discussion.** 0004 was correct but
  incomplete — it named chunk commits and missed that propose PRs
  are the more common reset trigger in practice. This memory is the
  refinement, not a replacement.
- **Fix proposals in the possible-fixes list above**, when a second
  `ops.*` proposal confirms the pattern is recurring enough to be
  worth structural attention.

Related:

- [[0004-ops-cutoff-resets-on-loop-code-merge]] — direct parent. Same
  underlying mechanism, different triggering commit. Memory 0004
  anticipated chunk commits resetting the cutoff; this memory covers
  propose-PR commits.
- [[0007-propose-coverage-only-counts-main-not-open-prs]] — same
  family of "the propose pipeline has subtle side effects on
  measurement that the proposer didn't anticipate." Both argue that
  the propose/remeasure pipeline's interaction with `ops.*` metrics
  deserves a structural audit.
- [[0006-presence-metrics-hide-broken-content]] — the non-tautological
  guard discipline this proposal used (and which worked, in principle,
  even though the guard reading itself was uninformative).
