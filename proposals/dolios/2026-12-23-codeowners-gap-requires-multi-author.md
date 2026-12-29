---
id:     dolios/2026-12-23-codeowners-gap-requires-multi-author
status: done
repo:   dolios
audit:  .dolios/metrics/dolios/history.jsonl#L13@2026-12-23T08:30:48Z
gap_ids:
  - review-e401f3007f
metrics:
  - gaps[gap_id=review-e401f3007f]
  - ops.duplicate_pr_tasks
frameworks:
  - "DORA: Streamlining change approval"
pitch: >-
  You rejected the straight "add a CODEOWNERS file" proposal two weeks ago
  (DM, 2026-12-07). Since then the picker keeps re-flagging the same gap,
  because the auditor fires it on any repo without CODEOWNERS regardless of
  how many authors the repo has. This proposal fixes the auditor: the "No
  CODEOWNERS" gap only fires once the repo has more than one author, so
  solo repos stop burning dispatcher time on a file that would do nothing.
  Small change, auditor-only — doesn't touch .github/.
opened:    2026-12-23
approved:  2026-12-23
done:      2026-12-23
---

# Gate the "No CODEOWNERS" gap on `commits.distinct_authors > 1`

> **Decision (autonomous decider, 2026-12-23): approved.** Small auditor-only fix (one condition + four unit tests) that stops the picker from recurring-dispatching on a gap the human already abandoned. Aligns the gap's firing condition with its own proposed_action: 'Require review from Code Owners' needs a reviewer other than the PR author, which is structurally impossible at distinct_authors==1. Reversible one-line revert, non-tautological guard via ops.duplicate_pr_tasks, pre-registers the bot-author inflation edge case as legitimate signal rather than noise. Doesn't change the gap_id hash, so the stable id still fires when a second human joins. New evidence vs the abandoned CODEOWNERS file proposal is the loop-waste cost (two dispatches in six weeks) and the different hypothesis (fix the auditor, not add a decorative file). Principles: Lean: eliminate waste; Flow: small batches; Modern SE: make the change easy; Mission: evidence over opinion; Operating discipline: reversible by default.

## Hypothesis

> Making the `review` CODEOWNERS gap conditional on
> `commits.distinct_authors > 1` in `services/auditor/audit.py:derive_gaps`
> should move gap `review-e401f3007f` from **present** in the dolios
> `gaps:` array to **absent** within **one audit cycle**, and should also
> stop the propose picker from re-dispatching on this gap for as long as
> the repo stays single-author, because the DORA capability the gap cites
> — *streamlining change approval* — presumes multiple potential
> reviewers to route between. On a one-author repo there is nothing to
> route and no one to require a review from.

This is an **auditor-improvement** experiment, not a file-add experiment.
It targets the picker/auditor feedback loop, not the repo's review
posture.

## Audit citation

- **Audit row:** `.dolios/metrics/dolios/history.jsonl` line 13 at
  `git_head: 1ef55d9eb9bc6ec2e0bb330f7ceee0bceb1338d6`
  (`audited_at: 2026-12-23T08:30:48Z`).
- **Gap targeted:** `review` / "No CODEOWNERS" (severity: `low`,
  `gap_id: review-e401f3007f`). Current `detail`: "Review-routing relies
  on humans remembering who to ask."
- **Supporting field on the same row:** `commits.distinct_authors: 1`.
  The repo has had a single distinct commit-author email across the full
  90-day lookback.
- **Frameworks:** `DORA: Streamlining change approval` — the *Accelerate*
  / State-of-DevOps characterisation of this capability is routing a PR
  to the right reviewer(s) **without the author having to remember who**.
  With a single reviewer-eligible human, the "right reviewer" is already
  determined; there is nothing for CODEOWNERS to streamline. GitHub's
  own CODEOWNERS docs reinforce this: the companion branch-protection
  rule ("Require review from Code Owners") requires a reviewer **other
  than the PR author** — impossible on a repo with one human author.

## Baseline

| Metric | Current | Source |
|---|---|---|
| `gaps[gap_id=review-e401f3007f]` presence in `gaps:` | **present** | audit row above |
| `commits.distinct_authors` *(context)* | `1` | audit row above |
| `ops.duplicate_pr_tasks` *(guard, 14-day window)* | `[]` | audit row above |

Non-metric context, for the Decision note:

- A prior proposal targeting the same gap — `2026-11-15-add-codeowners.md`
  — was **abandoned by the human owner on 2026-12-07 via Matrix DM**
  ("User requested in DM that we reject this"). No reason recorded in
  the proposal file.
- `.dolios/tick-log.jsonl` shows a **second** `propose-review-e401f3007f`
  dispatch on 2026-12-23 (this dispatch), because the abandoned proposal
  does not cover its gap (`ACTIVE_PROPOSAL_STATUSES` is
  `{"proposed", "approved", "implementing"}` per
  `services/coder/backlog.py:86`). Without a fix, this will keep
  recurring on every weekly audit as long as the repo remains
  single-author.

## Intervention

Single chunk. One execution PR, one source file + its test.

- [x] **Gate the CODEOWNERS gap on `distinct_authors > 1`** — in
  `services/auditor/audit.py`, the `derive_gaps` branch at the current
  line ~546 reads:

  ```python
  if not docs["codeowners_present"]:
      gaps.append({
          "area": "review",
          "severity": "low",
          "frameworks": ["DORA: Streamlining change approval"],
          "summary": "No CODEOWNERS",
          "detail": "Review-routing relies on humans remembering who to ask.",
          "proposed_action": (
              "Add CODEOWNERS once CI is in place and required-reviews can enforce it."
          ),
      })
  ```

  Change the guard to also require more than one distinct author in the
  lookback window, and widen the `detail` to name the heuristic so a
  reader seeing the gap on a multi-author repo understands why:

  ```python
  distinct_authors = metrics["commits"].get("distinct_authors", 0)
  if not docs["codeowners_present"] and distinct_authors > 1:
      gaps.append({
          "area": "review",
          "severity": "low",
          "frameworks": ["DORA: Streamlining change approval"],
          "summary": "No CODEOWNERS",
          "detail": (
              f"Repo has {distinct_authors} distinct commit authors in the "
              f"last {metrics['commits'].get('lookback_days', 90)} days but "
              "no CODEOWNERS routing — reviewers are assigned by whoever "
              "the PR author remembers to ping."
          ),
          "proposed_action": (
              "Add CODEOWNERS once CI is in place and required-reviews can enforce it."
          ),
      })
  ```

  Add unit tests in `services/auditor/test_audit.py`:
  - `distinct_authors == 1` with `codeowners_present == False` → gap **absent**.
  - `distinct_authors == 2` with `codeowners_present == False` → gap **present**,
    `detail` names the count.
  - `distinct_authors == 2` with `codeowners_present == True` → gap **absent**
    (regression: file still wins).
  - `commits: {"count": 0, "note": "..."}` (missing `distinct_authors`) with
    `codeowners_present == False` → gap **absent** (new-repo / no-git edge).

  Do NOT touch any other gap's emission logic; do NOT change the
  `_gap_id` hash inputs (keep `"review"` + `"No CODEOWNERS"` so the
  stable id `review-e401f3007f` still refers to this gap when it does
  fire on a multi-author repo).

That's the whole intervention.

## Measurement plan

- **Primary metric:** `review-e401f3007f` must be **absent** from the
  `gaps:` array in the next audit row for dolios after the chunk merges.
  This is the same `derive_gaps`-transitive check the LICENSE and
  SECURITY.md remeasures used.
- **Guard — `ops.duplicate_pr_tasks` (14-day window):** must not pick up
  a repeated `propose-review-*` entry in the post window. The current
  value is `[]`; a non-empty result with any `propose-review-*` task_id
  would mean the picker still thinks the gap is uncovered.
  - *Zero-tick caveat (memory 0004):* the chunk edits
    `services/auditor/`, which is **not** in `OPS_CODE_PATHS`
    (`services/coder`, `services/usage-gate`, `infra/hermes`,
    `employees`). So `ops.code_cutoff` does NOT reset on this merge
    and `ops.ticks` stays meaningful post-merge. Still require ≥3
    post-merge ticks before the `[]` is readable as "no duplicates";
    at 0 ticks it's trivially empty and the result is **inconclusive**.
- **Guard — no other `review`-area gaps lose their emission.** There is
  only one `review` gap today (`review-e401f3007f` itself); nothing else
  should change in `gaps:` as a consequence of this chunk. Verified at
  unit-test level since there is no multi-author repo in the fleet to
  test against live.
- **Sampling cadence:** one immediate remeasure after chunk merge, plus
  the next regular weekly audit.
- **Success threshold:**
  1. `review-e401f3007f` absent from the post audit's `gaps:` array, AND
  2. no `propose-review-e401f3007f` dispatch in `.dolios/tick-log.jsonl`
     for ≥14 days after the chunk merges (bounded by `ops.lookback_days`).
- **When to call it:** append the Outcome table once (1) is confirmed on
  the first post-merge audit; the (2) condition completes on the first
  weekly remeasure cadence after that.
- **What would falsify it:**
  - Post row still shows the gap → either the condition is wrong (e.g.
    operator precedence bug) or the `commits` subsection shape changed
    and `.get()` returned something unexpected. Both are caught at
    unit-test time; if the chunk still ships broken, open a follow-up
    chunk.
  - Post row drops the gap but a later audit (within 14 days, no new
    authors having joined) re-fires it → means `distinct_authors`
    non-deterministically crosses 1↔2 in the 90-day window, probably
    because of a one-off commit by a bot or a merge-commit author.
    Response in that case: either keep the `> 1` threshold and
    document the oscillation, or move to `> 1` over a shorter window,
    or add a `human_distinct_authors` metric that excludes bots.
    Pre-registered as a possible next proposal; not iterated in this
    one.
  - `ops.duplicate_pr_tasks` grows a new `propose-review-*` entry after
    the chunk merges → the picker's coverage logic sees the gap
    differently from the auditor. Investigate
    `services/coder/backlog.py:build_repo_backlog` — the picker consumes
    `gaps[]` directly, so a persistent duplicate would mean some other
    path to the gap. Not expected; gap suppression at the auditor is
    the single source of truth.

## Research / prior art

**Prior proposal on this gap:** `proposals/dolios/2026-11-15-add-codeowners.md`
(abandoned 2026-12-07 by human DM, no reason recorded). That proposal
added a one-line `* @steve-dolo` CODEOWNERS file. Its own *Effort &
risk* section conceded: *"with `distinct_authors == 1`, every line
resolves to the same handle. It's decoration pretending to be
structure."* The decider rule in `services/coder/decider.py:147` says a
new proposal must not "repeat an abandoned idea without new evidence."

**New evidence here (vs the abandoned proposal):**

1. The core limitation named by the abandoned proposal itself — that
   CODEOWNERS routing is decorative at `distinct_authors == 1` — is used
   here as *evidence the gap should not fire*, rather than as a caveat
   on shipping a file that does nothing. This is a different hypothesis
   under test, not a reformulation of the same intervention.
2. Empirical cost of leaving the auditor unchanged: two
   propose-dispatches burned on this gap in six weeks (2026-11-15 →
   abandoned #38-era PR; 2026-12-23 → this one). The autonomous-coder
   dispatcher spends the fleet's compute budget; recurring dispatches
   on a gap the owner has already rejected are pure waste by Lean
   principle 1.
3. The auditor's own `proposed_action` for this gap —
   *"Add CODEOWNERS once CI is in place and required-reviews can
   enforce it"* — names a condition that is **structurally impossible
   at `distinct_authors == 1`**: GitHub's "Require review from Code
   Owners" rule needs a reviewer other than the PR author. Making the
   gap conditional on `distinct_authors > 1` aligns the firing
   condition with the proposed-action condition.

**Alternatives considered:**

- **A. Don't change the auditor; add a `.dolios/decisions.yaml` listing
  gaps the owner has permanently declined, and have the picker consult
  it.** More general and would address any abandoned gap, not just this
  one. Rejected for now as *bigger batch for less certain value* (Lean
  §1): this specific gap has a principled, author-count-based reason to
  suppress, and the generic mechanism can be built when a second
  abandoned-but-recurring gap appears. Logged as a possible follow-up.
- **B. Picker-side cooldown: don't re-dispatch any `propose-<area>-<sig>`
  within N days of an abandoned proposal on the same gap.** Also more
  general, also addresses more failure modes (including the open-PR
  duplicate case in memory 0007). Rejected for the same reason — the
  smallest sufficient change is the auditor condition. The cooldown
  idea is logged for the next "picker repeats itself" incident; see
  [[0007-propose-coverage-only-counts-main-not-open-prs]] which already
  proposed cooldown as its own fix.
- **C. Lower the gap to `info` severity instead of suppressing it.**
  The V0 auditor has no `info` tier and the picker ranks by
  `SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}`; even at `low`
  the gap is pickable. Suppression is cleaner than a severity dance.
- **D. Delete the gap emission entirely.** Too aggressive. On a repo
  that genuinely has multiple reviewers, routing-via-CODEOWNERS is a
  legitimate DORA capability and worth surfacing. The conditional form
  preserves the gap for the case it was written for.

**Picked:** Conditional on `commits.distinct_authors > 1`, with the
`detail` string widened to name the count so the gap is self-explaining
when it does fire.

**External references:**

- GitHub Docs — [*About code owners*](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners)
  — confirms the "reviewer other than author" rule for branch
  protection's Code Owners enforcement.
- DORA / Accelerate (Forsgren, Humble, Kim, 2018) — ch. 5
  "*Approval processes*". The capability measured is *lead time for
  changes under a streamlined approval*, which is undefined with one
  possible approver.

## Effort & risk

- **Effort:** one chunk, ~3h dispatcher time. Touches two files:
  `services/auditor/audit.py` (one condition change + widened `detail`
  string) and `services/auditor/test_audit.py` (four new test cases).
  No CI wiring, no new dependencies, no new workflows.
- **Risks:**
  1. **Hiding a review-quality weakness the human wants to track.**
     With this change, a solo repo no longer shows a `review` gap in
     its audit row even though it still has no routing. **Mitigation:**
     the whole point of the abandoned proposal's Decision was that a
     decorative CODEOWNERS adds no real value at this size, so there is
     no review-quality signal to hide. If the human later changes their
     mind, this proposal is trivially reversible (revert one condition).
  2. **Bot commits inflate `distinct_authors`.** If Dependabot opens
     PRs that land as merge-commits attributing authorship to
     `dependabot[bot]@users.noreply.github.com`, `distinct_authors`
     flips to 2 and the gap re-fires. **Interpretation:** this is
     actually **correct behaviour**. When a bot is opening PRs, there
     is a non-trivial reviewer-routing decision to make (which human
     sees Dependabot PRs?) and CODEOWNERS is the native answer. If the
     gap re-fires for this reason, that's a legitimate signal, not
     noise. The widened `detail` string will say
     "Repo has 2 distinct commit authors..." which is literally true.
  3. **Threshold choice is argued, not measured.** Why `> 1` and not
     `>= 2 for 30 days`, `> 1 excluding bots`, or any of twenty other
     refinements? **Mitigation:** falsifiability clause above
     pre-registers the follow-up ("if `distinct_authors` oscillates
     across 1↔2 non-deterministically, refine the threshold"). We
     ship the simplest condition and let the data motivate complexity.
  4. **Proposal is a near-tautology on the measurement side.** The
     metric moves because we literally wrote the code to make it move
     — same critique that applied to the LICENSE and SECURITY.md
     proposals. **Mitigation:** the `ops.duplicate_pr_tasks` guard is
     the non-tautological check. If the picker keeps dispatching on
     this gap after the merge, the condition is broken even if the
     primary metric looks happy. Matches the discipline in memory
     [[0006-presence-metrics-hide-broken-content]].
- **Mitigations summary:** reversibility (one-line revert), unit-test
  coverage of all four branches, an operational guard
  (`ops.duplicate_pr_tasks`), and a pre-registered follow-up path if
  bot-author inflation turns out to matter.

## Outcome

Re-measured against audit row `.dolios/metrics/dolios/history.jsonl#L14@2026-12-23T10:30:37Z`
(`git_head: 2a893f57`), after chunk-1 (PR #72) merged.

| Metric | Baseline | Post-execution | Δ | Target | Verdict |
|---|---|---|---|---|---|
| `gaps[gap_id=review-e401f3007f]` presence | present | **absent** | present → absent | absent | **met** |
| `ops.duplicate_pr_tasks` *(guard)* | `[]` | `[]` | unchanged | no new `propose-review-*` | **inconclusive** (ops.ticks==2, below ≥3 floor) |

- **Did the hypothesis hold?** **Partially — primary met, guard
  inconclusive.** The `review-e401f3007f` gap is absent from the POST
  audit row's `gaps:` array, exactly as predicted — the auditor now
  suppresses it because `commits.distinct_authors == 1`. The
  `ops.duplicate_pr_tasks` guard reads `[]`, but the pre-registered
  inconclusive floor (≥3 post-cutoff ticks, per memory
  [[0004-ops-cutoff-resets-on-loop-code-merge]]) is not met —
  `ops.ticks == 2` in the POST row. So we can't yet say the picker has
  stopped re-dispatching; we can only say nothing has shown up in the
  2 ticks observed so far. The next weekly audit should resolve this.
- **Unexpected movement:** `ops.code_cutoff` reset from
  `2026-12-22T19:24:16Z` (PRE) to `2026-12-23T09:06:55Z` (POST). The
  Measurement plan asserted this would **not** happen because the
  chunk itself only touches `services/auditor/` (not in
  `OPS_CODE_PATHS`). That was true of the chunk, but **not of the
  propose PR that preceded it (#70, commit `96f1367`)**: the propose
  dispatcher wrote a new memory file at
  `infra/hermes/memories/0008-auditor-side-fix-for-rejected-gaps.md`,
  and `infra/hermes` IS in `OPS_CODE_PATHS`. Result: the cutoff moved
  to the propose-PR merge time, not to the chunk merge time, and the
  14-day ops window was reset to only ~1.5h of history at remeasure
  time. The guard was therefore inconclusive by construction. Context
  metrics all unchanged: `commits.distinct_authors` remains `1`;
  `commits.count` 50 → 54 (the 4 merges since PRE); `ci.success_rate_30d`
  0.976 → 0.98; everything else noise-level.
- **What we learned:**
  1. The non-tautological guard worked *in principle*: we caught that
     "metric moved because we wrote the code" is weak evidence, and
     specifically asked an operational signal to confirm. It's just
     that the signal is uninformative at the natural remeasure
     moment. Future `ops.*`-guarded proposals should either (a)
     require a *delayed* remeasure (new dispatcher capability), or
     (b) treat the first-remeasure guard reading as expected-noisy
     and instead rely on the next *weekly* audit to resolve it.
  2. **Memory [[0004]] was incomplete.** It names chunks that modify
     `OPS_CODE_PATHS` as the resetting event. But the propose PR
     itself — which lands *before* any chunk and routinely writes a
     new file under `infra/hermes/memories/` — is usually also in
     `OPS_CODE_PATHS` by construction. Any proposal that includes a
     memory write resets `ops.code_cutoff` at propose-PR merge time,
     not at chunk merge time. Updated this as a new memory.
  3. The auditor-side fix pattern ([[0008]]) worked end-to-end in
     under a day: one proposal, one chunk, one PR, metric flipped as
     predicted. This is a cleaner payoff than the "add a decorative
     file" variants of recent weeks and reinforces the memory 0008
     rule — fix the auditor's firing condition when the human
     rejects the gap, not the file.
  4. The `distinct_authors == 1` oscillation risk pre-registered in
     the falsifiability clause has not materialised yet. Dependabot
     is configured but hasn't opened any merge-authoring PRs yet; if
     it does, the gap will re-fire (per the author-inflation risk
     logged in §Effort & risk item 2) and that will be *legitimate
     signal*, not a bug.
