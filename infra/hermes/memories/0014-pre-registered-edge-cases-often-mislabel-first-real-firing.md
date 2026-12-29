---
name: pre-registered-edge-cases-often-mislabel-first-real-firing
description: When a proposal pre-registers an edge case as "legitimate signal if X ever happens," the first time X fires with real data, re-check whether that interpretation still holds — the pre-registered label is a theoretical prediction, not evidence, and is often wrong once empirical data arrives
metadata:
  type: feedback
---

# Pre-registered "legitimate signal" labels are predictions, not evidence

## The rule

When a proposal's §Effort & risk or §Measurement plan pre-registers a
measurement edge case with a label like *"if X happens, that's legitimate
signal, not noise"* or *"if the metric re-fires via mechanism M, treat
it as the intended trigger"* — and then X / M actually fires for the
first time — **do not take the pre-registered interpretation as
settled**. Re-check it against the empirical data as if it were a fresh
observation. The label was a theoretical prediction, written before
anyone had seen the case fire; the real firing is new evidence that can
confirm or falsify the prediction.

The specific failure mode to watch for: a pre-registered "legitimate
signal" label can silently convert the first real firing into a "no
action needed" outcome, because the proposal author at the time already
answered the question. But their answer rested on reasoning in the
abstract. Real data often falsifies the reasoning.

## Why

Concrete case: `proposals/dolios/2026-12-23-codeowners-gap-requires-multi-author.md`
gated the CODEOWNERS gap on `commits.distinct_authors > 1`. Its
§Effort & risk item 2 pre-registered:

> **Bot commits inflate `distinct_authors`.** If Dependabot opens PRs
> that land as merge-commits attributing authorship to
> `dependabot[bot]@users.noreply.github.com`, `distinct_authors` flips
> to 2 and the gap re-fires. **Interpretation:** this is actually
> **correct behaviour**. When a bot is opening PRs, there is a
> non-trivial reviewer-routing decision to make (which human sees
> Dependabot PRs?) and CODEOWNERS is the native answer. If the gap
> re-fires for this reason, that's a legitimate signal, not noise.

On 2026-12-29 the case fired: Dependabot merged two action-bump PRs,
`distinct_authors` flipped 1 → 2, the picker re-dispatched a
`propose-review-e401f3007f` task. At that point two readings were
available:

- **Reading A (accept the pre-registration):** the gap firing is
  legitimate signal, now draft a CODEOWNERS file.
- **Reading B (treat the firing as new data):** the human owner
  already rejected the file-add intervention in Dec 2026 because
  CODEOWNERS adds no routing value when there is still only one
  *human* reviewer. Dependabot opening PRs doesn't change the human
  reviewer situation. The firing is a measurement artifact.

Reading A was the pre-registered interpretation. Reading B is what the
data actually supports: the repo's human-reviewer situation is
identical to before the bot commits merged, and the author count
metric is counting the wrong population for the DORA capability it's
trying to measure. Reading B leads to a different proposal (add
`human_distinct_authors`, gate on that), implemented in
`proposals/dolios/2026-12-29-codeowners-gap-excludes-bot-authors.md`.

The pre-registration itself wasn't wrong as a precaution — it correctly
flagged the case for review. The failure mode would have been treating
the label as the answer, rather than as the question.

## How to apply

- **When writing a proposal with a §Measurement plan falsifiability
  clause or §Effort & risk mitigation that includes "if X happens, treat
  it as legitimate signal":** phrase the label as a provisional
  prediction, not a conclusion. E.g. "*if X happens, the first-cut
  reading is that it's legitimate signal; re-check against the specific
  data point when X first fires, because the signal might turn out to be
  a measurement artifact.*" Explicit in-text acknowledgement that the
  label is a hypothesis, not a settled interpretation, prevents the
  trap below.
- **When a pre-registered edge case fires** (identifiable by:
  `.dolios/tick-log.jsonl` dispatches a task the auditor just started
  emitting again, OR the daily report calls out the re-emergence of a
  previously-closed gap, OR a Measurement-plan clause reads "if Y, then
  Z" and Y just happened), **do not short-circuit to the pre-registered
  response**. Walk the data through from scratch:
  1. Does the pre-registered mechanism actually explain what happened?
     (Here: yes, Dependabot inflation was the mechanism.)
  2. Does the pre-registered interpretation still hold given the
     specific values? (Here: no — the mechanism fired but the
     "legitimate signal" conclusion didn't, because the second author
     wasn't a human reviewer.)
  3. Is the right response the pre-registered one, or does the data
     suggest a different proposal shape?
- **When reviewing a Decision note** that cites a pre-registered edge
  case as reason to approve/reject: the reviewer should check whether
  the proposer has treated the label as the answer. A proposal that
  says "the case fired, the pre-registration says it's legitimate,
  therefore we propose Y" has skipped a step. The reviewer should ask:
  "does the data confirm the pre-registered interpretation, or just
  that the pre-registered mechanism occurred?"
- **When writing the Outcome section of a proposal whose pre-registered
  case later fires:** record the empirical result, not the
  pre-registered label. The next proposer deserves to see what
  *actually happened*, not what the previous proposer predicted would
  happen.

## When NOT to apply this

- **Edge-case labels for clearly out-of-scope conditions** ("if the
  server loses power, don't worry about it here — that's a separate
  failure domain"). Those are scope boundaries, not predictions about
  measurement. This rule is specifically about labels that predict
  what a *measurement* will mean when it moves unexpectedly.
- **Edge cases that have already fired many times with the
  pre-registered interpretation holding.** After several empirical
  confirmations the pre-registration graduates to a settled
  convention. The rule is about the *first* real firing specifically.
- **Pre-registered responses for genuine falsification** ("if the
  metric moves wrong, open a follow-up chunk"). Those are action
  plans, not interpretation labels — the rule above doesn't apply to
  them.

## Apply to

- **`proposals/dolios/2026-12-29-codeowners-gap-excludes-bot-authors.md`**
  — direct instance. The 2026-12-23 proposal's §Effort & risk item 2
  pre-registered bot-author inflation as "legitimate signal"; the
  firing on 2026-12-29 re-tested and falsified that label.
- **Any future proposal whose Measurement plan or Effort & risk
  mitigations include an "if X, that's legitimate signal" clause.**
  Phrase it provisionally; re-test when X first fires.
- **Reviewers of the next proposal that targets a recurring gap where
  a prior fix pre-registered the recurrence mechanism.** Ask whether
  the pre-registered interpretation has been re-tested against real
  data, or just accepted on the strength of the earlier proposal's
  prediction.
- **When extending the auditor with a new metric gated by a condition
  on another metric,** think about the populations the condition
  measures. Here, `distinct_authors` counts machine authors too;
  `human_distinct_authors` is what the DORA capability actually
  cares about. The general question: *does the condition's measured
  quantity match the capability it's gating?* If a pre-registered
  interpretation ("count X includes Y, that's fine because Z") turns
  out to need Z to be true in practice, and Z isn't universally true,
  the condition is measuring the wrong population.

## Related

- [[0008-auditor-side-fix-for-rejected-gaps]] — the parent memory this
  refines. 0008 says: when a gap keeps recurring after a human
  rejection, fix the auditor to not emit the gap for this repo shape.
  This memory extends: even after one such fix lands, the fix's
  pre-registered edge cases are predictions that need their own
  re-test when they first fire. The CODEOWNERS gap required two
  auditor-side fixes in a row (`distinct_authors > 1` on 2026-12-23,
  then `human_distinct_authors > 1` on 2026-12-29) — the second fix
  is this memory's instance.
- [[0006-presence-metrics-hide-broken-content]] — same larger
  discipline: a metric's definition deserves as much scrutiny as the
  code that produces it. There, the critique was about presence
  booleans; here, about count metrics gating conditional gaps. In
  both cases, the question "does the signal actually measure the
  capability?" is the one worth asking first.
- [[0013-agreement-metrics-need-balanced-scoring]] — same family of
  "a metric's shape can be wrong even when the code is right." That
  memory's rule (balanced_pct vs plain agreement on imbalanced sets);
  this memory's rule (human count vs raw count for human-review
  capabilities). Both argue that pre-choosing the right population /
  weighting is cheaper than rescoring later.
