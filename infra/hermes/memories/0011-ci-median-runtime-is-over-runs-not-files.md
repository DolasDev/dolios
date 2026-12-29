---
name: ci-median-runtime-is-over-runs-not-files
description: ci.median_runtime_seconds is a median across workflow *runs*, not workflow *files* — a slow but weekly workflow added to a repo with many fast per-PR runs barely moves the median, so guard predictions that use the slow job's raw time over-estimate the impact by an order of magnitude
metadata:
  type: feedback
---

# `ci.median_runtime_seconds` is a median over runs, not files

## The rule

When a proposal adds a new CI workflow and predicts the impact on
`ci.median_runtime_seconds`, the right model is

    Δmedian ≈ slow_job_seconds × (slow_runs / all_runs_in_window)

not `Δmedian ≈ slow_job_seconds`. The auditor's median is computed
across every run returned by the GitHub Actions API inside the
lookback window (see `services/auditor/ci_api.py`), so a weekly
scheduled workflow is roughly `1 / (weekly_ratio × N)` of the sample
on a repo where per-PR CI runs tens of times a week. The visible
median move is close to zero.

## Why

Remeasure of
`proposals/dolios/2026-11-15-adopt-openssf-scorecard-workflow.md`
on 2026-12-29. The Measurement plan's guard section predicted:

> `ci.median_runtime_seconds`: `17s → unknown`. Scorecard's job
> typically runs 90–180s on a repo this size. The median across
> the two workflows will likely rise 30–60s […]

Reality: `17s → 20s`, Δ `+3s`. The prediction was off by ~10×.

Mechanism: in the 30-day POST window dolios had tens of ci.yml
runs (per-PR + push-to-main) and only ~1–2 Scorecard runs (weekly
cron + one push-to-main). Even if the Scorecard run took 180s,
its contribution to the sorted-runtimes list sits at the top end,
nowhere near the centre of the distribution — the median still
tracks the ci.yml median. The same is true for gitleaks (merged in
the same window): it runs on every PR, so its runtime *is*
represented in the median, but gitleaks happens to be fast too.

The misprediction didn't hurt anything (the guard was "no hard
target", and the real move was benign) but it means the Measurement
plan's guard-sizing reasoning was unreliable by an order of magnitude.
Future guard predictions should correct this.

## How to apply

- **When writing a proposal that adds a CI workflow**, estimate
  the workflow's run-frequency inside the auditor's lookback
  window (default 30 days) *before* predicting
  `ci.median_runtime_seconds` impact:
  - A **weekly scheduled** workflow contributes ~4 runs per 30
    days. On a repo with ≥20 per-PR runs in the same window, its
    contribution to the median is negligible — predict Δ ≈ 0.
  - A **per-PR** workflow contributes to the median roughly
    1:1 with the existing per-PR workflow. Predict Δ in terms of
    the ratio of its runtime to the incumbent's runtime, weighted
    by `(new_runs / total_runs)`.
  - A **push-to-main only** workflow contributes a small number
    of runs per week, similar to the weekly scheduled case.
- **When reading another proposal's `ci.median_runtime_seconds`
  guard prediction**, flag any prediction that cites the slow
  job's raw runtime without weighting by run frequency. The
  proposer has likely over-estimated by 5–10×.
- **When the median *does* move unexpectedly**, the cause is
  almost certainly a new per-PR workflow, not a new scheduled
  one. If a scheduled workflow's addition appears to move the
  median by more than a few seconds, something unexpected is
  happening to the per-PR run distribution — investigate there,
  not at the new workflow.

## When NOT to apply this

- **Repos with low per-PR CI activity.** On a repo where per-PR
  runs are rare (e.g. a library with 1 merge per week), a new
  weekly scheduled workflow doubles the sample and the median
  genuinely does shift halfway to the new workflow's runtime.
  The `(slow_runs / all_runs)` formula still applies — the
  ratio just isn't negligible. dolios has high per-PR activity
  from the auto-coder loop, which is why Scorecard's addition
  barely registered.
- **Predictions of p95 or max runtime impact.** Both p95 and
  max are sensitive to the tail; a slow scheduled workflow
  *will* appear there. Only the median absorbs the new
  distribution's presence into the body of the existing one.

## Apply to

- The next proposal that adds a new CI workflow (osv-scanner
  job, next-up `supply_chain` proposals, any proposal that
  adds a Scorecard-sibling action like
  `step-security/harden-runner`). Predict Δmedian in terms of
  run-frequency ratio, not raw job time.
- **Reviewers of CI-adjacent proposals** who are sanity-checking
  Measurement-plan guard predictions: a predicted Δmedian larger
  than a few seconds on a scheduled-only workflow is a red flag
  for this miscalibration.
- Future auditor work on richer CI metrics: if the auditor
  starts reporting p95 or max runtime alongside the median,
  proposals should guard against *those* tails for scheduled
  slow workflows, not the median.

Related:

- [[0006-presence-metrics-hide-broken-content]] — same general
  discipline of pairing a cheap metric with a cheap
  reality-check. In 0006 the discipline was "verify the
  downstream effect, not just the file bit"; here it's
  "verify the metric *shape* matches what you're predicting
  about it".
- [[0003-gh-actions-api-branch-filter-hides-pr-runs]] — the
  same auditor subsystem (`ci_api.py`) as the one that computes
  this median. That memory corrected the window-of-observation
  bug; this one corrects a calibration error in how the output
  is reasoned about.
