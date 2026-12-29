---
name: agreement-metrics-need-balanced-scoring
description: Any "agreement with reference answer" metric on a class-imbalanced eval set must score as balanced_pct (mean of per-class success rates), not plain agreement — otherwise a trivial baseline that always picks the majority class passes the bar
metadata:
  type: feedback
---

# "Agreement" metrics on imbalanced eval sets must be balanced_pct, not plain agreement

## The rule

If a proposal introduces a metric of the form "fraction of cases where
model M matches reference R" on a set where the reference answers are
class-imbalanced (e.g. 90 % approve / 10 % block, or 7/8 "this label" /
1/8 "other label"), define the metric as **balanced agreement** — the
unweighted mean of per-class success rates — from the start. Plain
agreement lets a trivial baseline that always outputs the majority class
match the model's score; the metric then can't tell any two candidates
apart.

Concretely, for a binary approve/block set:

```
balanced_pct = (good_cases_approved / n_good + bad_cases_blocked / n_bad) / 2
```

For multi-class (e.g. triage labels), it's the mean of per-label recall.

## Why

Chunks 1–4 of `proposals/dolios/2026-12-22-local-model-utilization.md`
used plain agreement at first. Run 1 (2026-12-26) scored
`qwen3.6:35b-a3b` at 97.7 % overall agreement across 44 cases — a
nominal pass of the proposal's 90 % bar. The same scorecard also
reported `trivial_baseline = 97.7 %`: a stub that approves every PR,
approves every proposal, and copies the start of the error message
for triage matched the model exactly. The 0 bad PRs in the run-1 eval
set meant "approve everything" had zero false positives to be counted
against it.

Chunk 2's eval-set rebuild (2026-12-28) added 15 planted-defect PRs
and 6 planted-defect proposals, then switched the scorer to
`balanced_pct`. The same `qwen3.6:35b-a3b` dropped from 97.7 % to
**70.0 %** on PR review (17/17 good + 6/15 bad) and **66.7 %** on
proposal decisions — the actual failure signal the proposal was
trying to measure. Without the `balanced_pct` change, run 3 would
have reported both 14 B candidates at ~100 % and the decision record
would have adopted a model that blocks nothing.

The cost of discovering this mid-experiment was one re-scoring pass
(`agreement.py` is deterministic and offline, so it replays saved
model outputs without re-running the model). Cheap this time because
the harness persisted raw responses. On a proposal whose harness only
persisted the score, this would have required a full re-run of every
model against every case — the 35 B MoE alone took ~2.4 h per full
run on dolo-llm.

## How to apply

- **When drafting a proposal that measures "agreement" on any set where
  the reference answers are not roughly uniform across classes**:
  specify `balanced_pct` (or mean-per-class-recall for >2 classes) in
  the Measurement plan, and name the "trivial baseline" explicitly as
  the floor the model must beat — not just the 90 % bar.
- **When building a harness that scores model outputs against a
  reference**, persist raw model responses to a file *alongside* the
  computed score. If the scoring definition turns out to be wrong, a
  deterministic offline re-score is a one-command fix; without the raw
  responses, every re-score costs a full benchmark run.
- **When reviewing a proposal with a declared "agreement %" metric**,
  ask: what fraction of the eval set's reference answers are in the
  majority class? If it's >70 %, require `balanced_pct` or an
  equivalent formulation. If it's 50/50 and the model's output space
  is also 50/50, plain agreement is fine.
- **When reviewing a remeasure Outcome** whose "agreement" number is
  within 1–2 points of the "approve everything" trivial baseline,
  treat it as "no signal," not as "model approximately matches
  reference." Memory [[0006-presence-metrics-hide-broken-content]]
  frames the general class: a metric that moves without the underlying
  behaviour moving is worse than no metric.

## When NOT to apply this

- **Balanced eval sets.** If the reference answers are ~50/50 across
  classes by construction, plain agreement = balanced agreement and
  there's no reason to prefer one over the other.
- **Metrics that aren't "match against reference".** Latency,
  availability, token throughput, cost — none of these have a
  class-imbalance failure mode. The rule is specific to
  categorical-agreement scoring.
- **Early exploratory probes** where "does the model even return
  parseable output?" is the question. Plain agreement is a reasonable
  one-line sanity check for "the harness works end-to-end"; just don't
  then promote that number to a reported metric without adding the
  balanced form.

## Apply to

- **Any future local-model proposal** that wants to re-measure one of
  the task types that missed in this one (PR review, proposal
  decisions, daily-report summary) — the Measurement plan must call
  `balanced_pct` and the trivial-baseline floor by name.
- **The shadow-mode follow-up ADR** that `docs/adr/0001-local-model-role.md`
  defers to (promotion of `qwen3:14b` on `failure_triage` once n ≥ 30):
  the shadow log's scorer must use per-label recall mean, not raw
  match rate against the deterministic signature, because signature
  frequencies are themselves imbalanced.
- **Any proposal that introduces a "does model X match the fleet's
  behaviour on task Y?" style metric** — e.g. a future "replace
  Claude's review with a cheaper model on low-risk PRs" proposal, or
  any A/B between two Claude versions on the daily-report summary
  task. Same failure mode: approve-everything or copy-the-input
  baselines will trivially match, and plain agreement won't catch
  them.

## Related

- [[0006-presence-metrics-hide-broken-content]] — same discipline, one
  layer up: the auditor's presence probes tell you "the file exists",
  not "the file works". This memory extends that to numeric metrics:
  "the score is high" doesn't mean "the model is doing the job" if a
  trivial baseline also scores high.
- [[0011-ci-median-runtime-is-over-runs-not-files]] — different
  class of metric-reasoning error (misreading the shape of the
  distribution), same larger theme that a metric's definition
  deserves as much review as the code that produces it.
- [[0004-ops-cutoff-resets-on-loop-code-merge]] and
  [[0009-propose-pr-memory-write-resets-ops-cutoff]] — same pattern
  from a different angle: a metric that is technically "green" but
  computed over a near-empty window reads as success when it's
  actually silence. Balanced scoring prevents the inverse: a metric
  that is "green" because the sample is biased toward the easy class.
