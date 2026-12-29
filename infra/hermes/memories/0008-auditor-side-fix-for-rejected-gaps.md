---
name: auditor-side-fix-for-rejected-gaps
description: When the picker keeps re-dispatching on a gap the human has rejected, the right fix is usually to make the auditor's gap-emission conditional on the repo signal that explains the rejection — not to re-propose the file in a nicer wrapper
metadata:
  type: feedback
---

# When a gap keeps recurring after a human rejection, fix the auditor, not the file

## The rule

If the autonomous picker re-dispatches `propose-<area>-<sig>` on a gap
where the prior proposal was **abandoned by the human** (not by the
decider, not by a CI failure), the first thing to ask isn't "what better
proposal could satisfy this gap?" — it's "what repo signal would have
told the auditor this gap didn't apply to this repo in the first place,
and should the gap's emission be conditional on that signal?"

The abandoned proposal almost always contains the answer, in its
Effort & risk or Alternatives sections — the same caveats the proposer
wrote as excuses for shipping the file anyway are the evidence that the
gap shouldn't fire for this repo shape.

## Why

The picker and the auditor are decoupled by design: the auditor emits
gaps, the picker dispatches on uncovered gaps. Abandoned proposals do
not cover their gap (see `services/coder/backlog.py:86` —
`ACTIVE_PROPOSAL_STATUSES = {"proposed", "approved", "implementing"}`),
so the picker will keep selecting the gap on every subsequent weekly
audit until **one of**:

1. a proposal lands with `status: approved | implementing | done`, or
2. the gap stops appearing in `derive_gaps(metrics)`.

A human-rejected gap means the fleet has already decided option (1) is
unwelcome. The only remaining safe mechanism to stop the recurrence is
(2) — and that means changing the auditor.

**Picker-side cooldowns (e.g. "don't re-dispatch within N days of an
abandoned proposal") are a tempting generic alternative but they're
blunt**: they pause *all* propose work on the gap for N days, even if
the repo's state later changes in a way that makes the gap relevant
again (e.g. `distinct_authors` goes from 1 → 3 after an onboarding).
An auditor-side condition that names the actual repo signal
(`distinct_authors > 1`, `has_npm_lockfile`, `has_api_boundary`, …)
re-fires automatically when the signal flips. It's the right shape of
change *and* self-correcting.

## The pattern to look for in the abandoned proposal

The abandoned proposal's own text will usually acknowledge the repo
signal that makes the intervention decorative. Grep terms:

- "with one owner / single author / only maintainer"
- "decorative", "checks the box", "near-tautology"
- "future-expansion trap", "becomes load-bearing only when"
- "trivially", "no second-order effect", "single-file presence flip"

Each of those is a hint that the proposer felt the file was beneath the
bar for *this* repo but shipped it anyway to clear the audit. If the
human then rejected it, the hint becomes the gap-suppression condition.

## How to apply

When writing the next proposal on a recurring gap where the picker is
re-dispatching after a human abandonment:

1. **Read the abandoned proposal's Effort & risk and Alternatives
   sections first.** Note any sentence of the form "with condition C,
   this intervention adds nothing." `C` is your candidate gap-emission
   condition.
2. **Check the audit row** for a metric that already measures `C`. The
   V0 auditor has rich context: `commits.distinct_authors`, `ci.*`,
   `shape.*`, `dependencies.*`, `commits.count`. If the condition is
   already measured, the auditor-side fix is one `and <condition>`
   clause in `services/auditor/audit.py:derive_gaps` plus unit tests.
3. **If no existing metric captures `C`**, that's a two-chunk proposal:
   chunk 1 adds the metric, chunk 2 makes the gap conditional on it.
   Still probably cheaper than repeatedly dispatching on the gap.
4. **The new evidence that distinguishes this from the abandoned
   proposal** (required by the decider's "don't repeat an abandoned
   idea without new evidence" rule, see `decider.py:147`) is: *the
   abandoned proposal was about satisfying the gap; this one is about
   whether the gap should fire at all for this repo shape.* That's a
   different hypothesis under test.
5. **Keep the gap's `_gap_id` hash inputs unchanged** (area + summary).
   The id must remain stable: a multi-author repo that later lacks
   CODEOWNERS should produce the same `review-e401f3007f` id so audit
   history stays comparable.

## When NOT to apply this

- **Gap is unambiguously required by law / platform / security
  standard** (e.g. `LICENSE` for a public repo, `SECURITY.md` for an
  org-owned repo on GitHub). Suppressing the gap because the owner
  rejected the first proposal would hide a real obligation. Push back
  in the proposal, don't suppress silently.
- **Abandonment reason was proposal-shape, not gap-validity** (e.g.
  "wrong tool" / "wrong scope" / "do it after X"). The gap still
  matters; the next proposal needs to be a better *intervention*, not
  a suppression of the gap.
- **Multiple repos in the fleet have the same gap and some would still
  benefit from the intervention.** A per-repo opt-out (e.g. a
  `.dolios/decisions.yaml`) is the right mechanism, not a global
  auditor condition. Suppress globally only when the condition is a
  real repo-shape property, not a per-repo preference.

## Apply to

- The current proposal
  `proposals/dolios/2026-12-23-codeowners-gap-requires-multi-author.md`,
  which gates the `review-e401f3007f` gap on
  `commits.distinct_authors > 1` after the straight-file proposal was
  abandoned on 2026-12-07.
- **Any future gap-recurrence after abandonment** in dolios or a
  sibling repo. First question to ask: *which repo signal would have
  made this gap not fire?* — before drafting any content.
- **Reviewers of auto-coder PRs** that re-propose a previously
  abandoned gap: check whether the new proposal's hypothesis is
  genuinely different (shape of change, not just wording of the same
  change). The decider should do this, but reviewers are the
  second line.

Related:

- [[0006-presence-metrics-hide-broken-content]] — same critique (the
  auditor's V0 presence probes don't verify downstream effect), applied
  in the *opposite* direction: there, the metric moves but the
  behaviour doesn't; here, the metric fires on a repo where the
  behaviour-it-measures is impossible. Both argue the same general
  discipline: the auditor's gap definitions deserve as much thought as
  the proposals that chase them.
- [[0007-propose-coverage-only-counts-main-not-open-prs]] — related
  "picker re-proposes when it shouldn't" family, but that one is about
  an open-PR race; this one is about a merged-and-abandoned proposal.
  The picker-cooldown idea from 0007 would cover both, at the cost of
  being broader than either specific fix.
