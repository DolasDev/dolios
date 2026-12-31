---
id:     dolios/2026-12-30-diagnose-stuck-prs
status: approved
repo:   dolios
audit:  n/a — human-directed, from a review session on 2026-12-30
gap_ids: []
metrics:
  - prs.backtest_correct           # of the 8 stuck PRs below, how many get the right owner and next step
  - prs.loop_owned_stuck_now       # PRs open > 24 h whose next step belongs to the loop
  - prs.dependabot_without_verdict # open Dependabot PRs > 24 h old with no review verdict
  - prs.stuck_30d                  # context: PRs closed in the last 30 days after > 24 h open
frameworks:
  - "DORA: Streamlining change approval"
  - "SRE: Eliminating toil"
pitch: >-
  When a pull request gets stuck, the loop should say why, whose move it is
  and what to do next, instead of just listing it as open. It should also
  review Dependabot's PRs, which nothing looks at today. Four small PRs; the
  main risk is reviewing text written by outsiders, so those reviews never
  merge anything.
opened:    2026-12-30
approved:  2026-12-31
done:      null
---

# Say why a PR is stuck and whose move it is

> **Decision (autonomous decider, 2026-12-31): approved.** This measures how long PRs wait, gives every open PR a cause, an owner and a next step, re-queues approved merges that were dropped, and adds comment-only reviews of Dependabot PRs. I approve because the code confirms the gap: the tender leaves approved PRs alone and ignores Dependabot, and the daily report gives every open loop PR the same vague line. The four chunks are small and revertible, and the backtest can fail. Main condition: the current review path can auto-merge on approve, closes the PR on reject, and puts the PR body in the prompt, so chunk 4 needs a separate comment-only path with tests proving no verdict can merge, close or repair a Dependabot PR. The two 'now' metrics could read 0 just because nothing is stuck that day, so the Outcome should rest mainly on the backtest and not claim faster merges. Principles: Limit work in progress; Small batches; Surface bad news early; Never trust input; Least privilege; Mission: evidence over opinion.

## Hypothesis

> If the loop gives every open PR a **cause**, an **owner** (loop or human)
> and a **next step**, and reviews Dependabot PRs too, then it will name the
> right owner and next step for **at least 7 of the 8** PRs that got stuck in
> the last 30 days, and **no** PR will sit for more than 24 h waiting on the
> loop. The mechanism: today a stuck PR looks the same whether it needs a
> repair, a review or a human merge, so nobody knows whose move it is.

## Audit citation

- **Audit row:** none. The auditor doesn't measure PR waiting time, so it
  can't raise this gap. Chunk 1 fixes that.
- **Frameworks:** `DORA: Streamlining change approval` (time spent waiting for
  approval is lead time) and `SRE: Eliminating toil` (people keep doing the
  same unblocking by hand).

## Baseline

From `gh pr list` on 2026-12-30, counting loop PRs (`auto/coder/*`) and
Dependabot PRs. "Stuck" means open for more than 24 h.

| Metric | Current | Source |
|---|---|---|
| `prs.stuck_30d` | **8 of 35** closed 2026-11-30 to 2026-12-30 (1,355 PR-hours) | table below |
| `prs.backtest_correct` | not measured | set up in chunk 2 |
| `prs.loop_owned_stuck_now` | not measured | set up in chunk 3 |
| `prs.dependabot_without_verdict` | 0 today: #97 and #98 have no verdict but are under 24 h old. Both of the last two (#58, #59) got none in 147 h | GitHub |

| PR | Hours open | What it was waiting for |
|---|---|---|
| #52 | 521 | human merge (protected path) |
| #48 | 131 | human merge, and its `scan` check failed until it was reworked |
| #66 | 138 | human merge, though it had red CI and needed fixes |
| #67 | 137 | human merge, though it needed fixes |
| #58, #59 | 147 each | review: nothing in the loop looks at Dependabot PRs |
| #64 | 67 | repair (merge conflict) |
| #77 | 66 | rework of its eval set; replaced by #78 |

All eight were cleared by hand. From 2026-12-23T11:30Z until #75 merged late on
2026-12-28, 78 of 90 ticks were `empty` while these PRs sat open.

**What already exists, so this proposal doesn't rebuild it:**

- #57 (2026-12-22): the picker skips a chunk whose PR is open, for 48 h after
  each collision. Before that, #48 and #52 used up 301 ticks between them.
- #75 (2026-12-28): `tender.py` repairs or reviews the loop's own stuck PRs. It
  covers the #64 case and #66's red CI. It hasn't acted on a real PR yet: there
  were no `tend` ticks in the 36 ticks after it merged.

**What's still missing:**

1. No measurement of how long PRs wait, or on whom.
2. The daily report says open PRs are "usually held for your merge (protected
   paths) or waiting on CI", which doesn't tell the human what to do.
3. An approved PR with nothing queued to merge it is left alone for good.
4. Dependabot PRs get no review.

## Intervention

- [x] **Measure PR waiting time** — in `services/auditor/`, add a `prs` metric block from the GitHub API: `closed_30d`, `stuck_30d` and `stuck_hours_30d`, for loop and Dependabot PRs, listing the stuck PR numbers. Without a token, or on an API error, report nulls and a note naming the HTTP status, as `ci_api.py` does. Compute it from GitHub, not the tick log, so a merge to loop code doesn't reset it. Emit no gap yet. Unit tests with a mocked API.
- [x] **Diagnose every open PR** — add a pure function `diagnose(pr, rows, state, protected)` to `services/coder/tender.py` that returns `cause`, `owner` (`loop`, `human` or `ci`) and `next_step`. Causes: conflict, red CI, changes requested, no verdict, CI pending, approved and held for a human merge, approved with no auto-merge queued, out of attempts, unknown. `unknown` belongs to the human, so nothing is hidden. The daily report's "Needs you" section shows cause, hours open, reviewer verdict and next step for each PR. Backtest: add fixtures for the 8 PRs above as they stood 24 h after opening, rebuilt from their commits, checks and comments, with the expected owner and next step written down before running `diagnose`.
- [ ] **Act on the loop's own share** — when `diagnose` says "approved with no auto-merge queued" and the PR touches no protected path, the tender queues the merge again, using the existing protected-path check. The auditor reports `prs.loop_owned_stuck_now` and raises a gap when it is above 0, naming the PRs and causes.
- [ ] **Review Dependabot PRs, never merge them** — let the tender pick `review` for PRs whose author is Dependabot (check the author, not the branch name) and whose branch is in this repo. Post the verdict as a comment for the human. On a conflict, comment `@dependabot rebase` once. Never repair these PRs or queue auto-merge for them, whatever files they touch; add a test that proves it. Leave the PR body out of the review prompt, because it quotes release notes written by outsiders. The auditor reports `prs.dependabot_without_verdict`.

## Measurement plan

- **When to call it:** right after the last chunk merges. The backtest and the
  two "now" metrics can be read at once and don't need a waiting period.
- **Success threshold (all three):**
  1. `prs.backtest_correct` ≥ 7 of 8.
  2. `prs.loop_owned_stuck_now` = 0.
  3. `prs.dependabot_without_verdict` = 0.
- **Context only:** `prs.stuck_30d`. Its window still holds the old PRs for
  30 days, so it can't show success on the first re-measure. Report it, but
  don't base the verdict on it.
- **After closing:** weekly audits keep reporting these metrics, and the new
  gap reopens the question if a PR gets stuck on the loop again.
- **What would falsify it:**
  - Backtest ≤ 6 of 8: the causes are wrong. List the misses, and fix or
    abandon.
  - PRs still wait days with `owner: human` and a clear next step: missing
    information wasn't the bottleneck. The next experiment should then make
    merging cheaper or review the protected list, not add more alerts.

**Limits of the evidence.** Eight PRs is a small sample, and they shaped the
design, so the backtest shows the causes are covered, not that future PRs will
move faster. #75 landed just before this, so a later drop in `stuck_30d` can't
be credited to this proposal alone.

## Research / prior art

- Memory `0010-watchdog-alerts-dont-shorten-mttr-on-their-own`: a page isn't
  enough; it should say what to do. That's why this adds a next step to the
  existing daily report and sends no new alerts.
- Memory `0015-chunk-picker-reselects-chunks-with-open-prs` says the picker
  picks such a chunk again "at every eligible tick". Since #57 that is about
  once per 48 h per PR. Its suggested picker fix is **not** included: the loop
  had 17 `empty` ticks in the 36 after #75, so ticks aren't scarce.
- **Considered: merging protected PRs from Matrix.** Would cut the human wait
  most, but it gives a chat agent the power to merge protected code. Not
  without evidence that the diagnosis alone falls short.
- **Considered: auto-merging Dependabot patch updates.** Rejected: most touch
  `.github/` or hashed CI tools, which are protected on purpose.
- **Considered: more pings about held PRs.** Rejected because of memory 0010.

## Effort & risk

- **Effort:** 4 PRs. Chunks 2 to 4 touch `tender.py`, which is protected, so
  they need a human merge themselves.
- **Prompt injection through Dependabot PRs.** The reviewer runs Claude with
  permission checks off. *Mitigation:* no PR body in the prompt, no merge or
  repair for these PRs, and the human still decides. The diff itself remains
  a smaller exposure.
- **Queueing a merge again by mistake.** *Mitigation:* only with an `approve`
  verdict newer than the last repair, green CI and no protected files; the
  protected-path check already fails closed.
- **A wrong diagnosis hides a PR.** *Mitigation:* every open PR stays in the
  report, and `unknown` goes to the human.
- **Cost:** one review per Dependabot PR, about $0.30 notional.
- **Rollback:** each chunk reverts on its own.

**Principles:** §1 "Limit work in progress" (finish before starting), §5
"Surface bad news early", §6 "Never trust input" and "Least privilege",
Mission: "Prefer evidence over opinion".

## Outcome

TBD — appended after the re-measure step.
