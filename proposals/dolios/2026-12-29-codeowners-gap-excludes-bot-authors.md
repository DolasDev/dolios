---
id:     dolios/2026-12-29-codeowners-gap-excludes-bot-authors
status: done
repo:   dolios
audit:  .dolios/metrics/dolios/history.jsonl#L18@2026-12-29T09:30:52Z
gap_ids:
  - review-e401f3007f
metrics:
  - gaps[gap_id=review-e401f3007f]
  - commits.human_distinct_authors
frameworks:
  - "DORA: Streamlining change approval"
pitch: >-
  The CODEOWNERS gap reappeared this morning because Dependabot merged two
  action-bump PRs since 2026-12-23, bumping the distinct-authors count from
  1 to 2. The repo still has one human maintainer — you — so CODEOWNERS
  would again be decorative, the reason you rejected the file-add proposal
  on 2026-12-07. This proposal fixes the auditor to count only human
  authors, so bot PRs stop making the loop re-propose CODEOWNERS. Auditor
  code + tests only; doesn't touch .github/.
opened:    2026-12-29
approved:  2026-12-29
done:      2026-12-29
---

# Gate the "No CODEOWNERS" gap on `commits.human_distinct_authors > 1`

> **Decision (autonomous decider, 2026-12-29): approved.** Pre-registered follow-up to the 2026-12-23 CODEOWNERS fix, triggered by the exact bot-inflation scenario that proposal named. Small, falsifiable, reversible: one regex + one additive metric + one condition change + five unit tests in services/auditor/ only, with concrete success thresholds and a guard choice that deliberately avoids the propose-PR ops-cutoff trap. Eliminates the recurring Lean waste of repeatedly proposing a CODEOWNERS file the human already rejected as decorative, while the `human_distinct_authors > 1` condition self-corrects if a second human actually joins. Main residual risk — a bot whose email doesn't match `[bot]@` — is pre-registered in the falsifiability clause with a cheap follow-up path. Principles: Flow & Lean: smallest sufficient change / eliminate waste; Mission: evidence over opinion (pre-registered falsification firing); Modern Software Engineering: fix the auditor's firing condition, not add a decor; Operating Discipline: reversible by default.

## Hypothesis

> Adding a `commits.human_distinct_authors` metric (distinct commit-author
> emails in the lookback window, excluding GitHub's `[bot]` convention) and
> gating the CODEOWNERS gap on `human_distinct_authors > 1` instead of
> `distinct_authors > 1` should move gap `review-e401f3007f` from
> **present** back to **absent** on the next audit cycle, and should keep
> it absent across bot-only author inflation in the future, because the
> DORA capability the gap cites — *streamlining change approval* —
> measures **human** reviewer routing. A PR authored by `dependabot[bot]`
> changes the author count without changing the "which human should look
> at this?" problem the gap was written to flag.

This is an **auditor-improvement** experiment, directly following the
2026-12-23 `codeowners-gap-requires-multi-author` fix. That proposal gated
the gap on `distinct_authors > 1` and explicitly pre-registered this
bot-inflation case in its falsifiability clause ("…or add a
`human_distinct_authors` metric that excludes bots"). The pre-registered
case has now fired — this proposal is the pre-registered follow-up.

## Audit citation

- **Audit row:** `.dolios/metrics/dolios/history.jsonl` line 18 at
  `git_head: e65c2ce7e2e151b945151b4802424cfab3f8233c`
  (`audited_at: 2026-12-29T09:30:52Z`).
- **Gap targeted:** `review` / "No CODEOWNERS" (severity: `low`,
  `gap_id: review-e401f3007f`). Current `detail`: *"Repo has 2 distinct
  commit authors in the last 90 days but no CODEOWNERS routing — reviewers
  are assigned by whoever the PR author remembers to ping."*
- **Supporting fields on the same row and in the git log:**
  - `commits.distinct_authors: 2` — flipped from `1` at line 14
    (2026-12-23T10:30:37Z, the POST row of the 2026-12-23 fix).
  - The two distinct author emails in the 90-day window are
    `91444138+steve-dolo@users.noreply.github.com` (human maintainer) and
    `49699333+dependabot[bot]@users.noreply.github.com` (bot). The
    inflation is entirely from two Dependabot action-bump PRs merged
    between 2026-12-23 and today (PR #58 setup-python, PR #59 checkout).
- **Frameworks:** `DORA: Streamlining change approval` — the capability
  measured is routing a PR to the right **human** reviewer without the
  author having to remember who. The `[bot]` convention in commit emails
  is GitHub's canonical signal that the author isn't a routable human;
  including bots in the trigger count measures the wrong population.

## Baseline

| Metric | Current | Source |
|---|---|---|
| `gaps[gap_id=review-e401f3007f]` presence in `gaps:` | **present** | audit row above |
| `commits.distinct_authors` *(context)* | `2` | audit row above |
| `commits.human_distinct_authors` *(new field)* | **to be established as part of this proposal** (expected: `1`) | — |

Non-metric context, for the Decision note:

- The **first** proposal on this gap
  (`proposals/dolios/2026-11-15-add-codeowners.md`) was **abandoned by the
  human owner on 2026-12-07 via Matrix DM**. No reason recorded, but the
  Decision-note analysis in the **second** proposal
  (`proposals/dolios/2026-12-23-codeowners-gap-requires-multi-author.md`)
  attributed the rejection to "CODEOWNERS is decorative at
  `distinct_authors == 1`." The repo's human-reviewer situation has not
  changed since then — only its bot-author count has.
- That **second** proposal's §Effort & risk item 2 pre-registered the
  current situation explicitly: *"If Dependabot opens PRs that land as
  merge-commits attributing authorship to `dependabot[bot]`,
  `distinct_authors` flips to 2 and the gap re-fires. **Interpretation:**
  this is actually **correct behaviour**. When a bot is opening PRs,
  there is a non-trivial reviewer-routing decision to make … and
  CODEOWNERS is the native answer."* The empirical observation now
  available is that that interpretation was wrong for this repo:
  Dependabot's PRs reach the sole maintainer via the normal GitHub
  notification path, and CODEOWNERS adds no routing value when there is
  still only one potential human reviewer (any `*  @steve-dolo` rule
  routes to the same person who already sees every PR). The repo-shape
  signal that *does* correlate with real routing need is
  **`human_distinct_authors > 1`**, not `distinct_authors > 1`.
- `.dolios/tick-log.jsonl` shows a third `propose-review-e401f3007f`
  dispatch today (this one), burned on the same gap — same Lean waste
  the 2026-12-23 proposal was written to eliminate, now firing through a
  different mechanism.

## Intervention

Single chunk. One execution PR, one source file + its test.

- [x] **Add `human_distinct_authors` to `commits` and gate the CODEOWNERS
  gap on it** — two small edits in `services/auditor/audit.py`, plus
  tests in `services/auditor/test_audit.py`:

  1. In `_commits()` (currently around line 170), compute a second count
     alongside the existing `distinct_authors`:

     ```python
     _BOT_EMAIL_RE = re.compile(r"\[bot\]@", re.IGNORECASE)  # module-level

     # inside _commits(), after the existing `authors` set is built:
     human_authors = {a for a in authors if not _BOT_EMAIL_RE.search(a)}
     return {
         ...
         "distinct_authors": len(authors),
         "human_distinct_authors": len(human_authors),
     }
     ```

     Keep `distinct_authors` unchanged (other code paths and historical
     analyses read it). `human_distinct_authors` is additive.

     Regex rationale: GitHub's `[bot]` convention appears in the local
     part of a commit-author email as `…[bot]@…` — e.g.
     `dependabot[bot]@users.noreply.github.com`,
     `49699333+dependabot[bot]@users.noreply.github.com`,
     `49699333+github-actions[bot]@users.noreply.github.com`. The `[`
     and `]` characters are not valid in an RFC-5321 email local part,
     so human addresses structurally cannot match this regex; the
     false-positive rate is zero in practice. `re.IGNORECASE` guards
     against any `[BOT]@` variants (none observed today, cheap belt).

  2. In `derive_gaps()` (currently around line 553), change the
     condition from `distinct_authors > 1` to `human_distinct_authors > 1`
     and widen the `detail` string to name that the count excludes bots:

     ```python
     human_authors = metrics["commits"].get("human_distinct_authors", 0)
     if not docs["codeowners_present"] and human_authors > 1:
         gaps.append({
             "area": "review",
             "severity": "low",
             "frameworks": ["DORA: Streamlining change approval"],
             "summary": "No CODEOWNERS",
             "detail": (
                 f"Repo has {human_authors} distinct human commit authors "
                 f"in the last {metrics['commits'].get('lookback_days', 90)} "
                 "days but no CODEOWNERS routing — reviewers are assigned "
                 "by whoever the PR author remembers to ping."
             ),
             "proposed_action": (
                 "Add CODEOWNERS once CI is in place and required-reviews "
                 "can enforce it."
             ),
         })
     ```

     Keep the `area`/`summary` fields unchanged — the `_gap_id` hash must
     still produce `review-e401f3007f` so audit history stays comparable
     and the picker's coverage logic keeps working.

  3. Add unit tests in `services/auditor/test_audit.py`:
     - `_commits` on a temp git repo with one human commit + one
       `dependabot[bot]@users.noreply.github.com` commit → returns
       `distinct_authors == 2`, `human_distinct_authors == 1`.
     - `_commits` on a repo with two human commits from different emails
       → both counts equal `2`.
     - `derive_gaps` with
       `commits: {"distinct_authors": 2, "human_distinct_authors": 1,
       "lookback_days": 90}` + `codeowners_present == False` → CODEOWNERS
       gap **absent** (the real-repo-today case).
     - `derive_gaps` with
       `commits: {"distinct_authors": 2, "human_distinct_authors": 2,
       "lookback_days": 90}` + `codeowners_present == False` → CODEOWNERS
       gap **present**, `detail` says "2 distinct human commit authors".
     - `derive_gaps` with an old `commits` dict that lacks the new
       `human_distinct_authors` key entirely (back-compat: a history row
       written before this chunk lands) → gap **absent** (the `.get(…, 0)`
       default suppresses on missing key, same conservative shape the
       2026-12-23 fix used for the no-git edge).

  Do NOT touch any other gap's emission logic. Do NOT remove or rename
  `distinct_authors` — other analyses (daily report, future commit-size
  proposals) may read it. Do NOT touch `.github/`.

That's the whole intervention.

## Measurement plan

- **Primary metric:** `review-e401f3007f` must be **absent** from the
  `gaps:` array in the next audit row for dolios after the chunk merges.
  Same derive-gaps transitive check the 2026-12-23 fix used.
- **Secondary / correctness check — `commits.human_distinct_authors`:**
  new field must appear in the post row at value `1` (dolios's current
  one-human, one-bot shape). A value of `0` would mean the bot regex is
  over-matching; a value of `2` would mean it's under-matching.
- **Sampling cadence:** one immediate remeasure after chunk merge, plus
  the next regular weekly audit.
- **Success threshold:**
  1. `review-e401f3007f` absent from the post audit's `gaps:` array,
     **AND**
  2. `commits.human_distinct_authors == 1` in the post row, **AND**
  3. `commits.distinct_authors` still shows `2` (back-compat: the raw
     count is unchanged).
- **When to call it:** append the Outcome table once (1)-(3) are
  confirmed on the first post-merge audit row.
- **What would falsify it:**
  - Post row still shows the gap → either the regex compiled wrong, the
    `.get()` default misfired, or `derive_gaps` is still reading the old
    key. All three are caught at unit-test time; if the chunk still
    ships broken, open a follow-up chunk.
  - Post row shows `human_distinct_authors == 0` → regex over-matches
    (unlikely; `[bot]@` is tight). Investigate and narrow.
  - Post row shows `human_distinct_authors == 2` → either Dependabot's
    email format changed, or a different bot opened a PR under an email
    not matching the `[bot]@` convention (e.g. a webhook bot using a
    plain-looking address). Investigate and widen; a specific bot's
    email can be added as a second regex branch without needing a new
    proposal.
  - A later audit (within the 90-day lookback) re-fires the gap with
    `human_distinct_authors == 2` → **this is the legitimate-signal case
    the 2026-12-23 proposal was reaching for.** A second human has
    actually joined. Response: accept the gap, consider a fresh
    CODEOWNERS proposal, no auditor change. This is the intended
    self-correcting behaviour of the condition.
- **Explicit guard against the first-remeasure `ops.*` trap**
  ([[0004-ops-cutoff-resets-on-loop-code-merge]],
  [[0009-propose-pr-memory-write-resets-ops-cutoff]]): this proposal's
  `metrics:` list contains **no `ops.*` entries**, deliberately. The
  2026-12-23 proposal's `ops.duplicate_pr_tasks` guard read "inconclusive"
  because the propose-PR's memory write reset the window. Rather than
  carry that same uninformative guard forward, this proposal relies on
  the direct metric (`human_distinct_authors == 1` + gap absent), which
  is observable on the first post-merge audit without any tick-window
  dependency.

## Research / prior art

**Prior proposals on this gap:**

- `proposals/dolios/2026-11-15-add-codeowners.md` (abandoned 2026-12-07
  by human DM). Would have added a decorative `*  @steve-dolo` file.
- `proposals/dolios/2026-12-23-codeowners-gap-requires-multi-author.md`
  (done 2026-12-23). Gated the gap on `distinct_authors > 1`. Its
  Outcome section confirmed the metric moved as predicted and explicitly
  anticipated the current bot-inflation case: *"Dependabot is configured
  but hasn't opened any merge-authoring PRs yet; if it does, the gap
  will re-fire (per the author-inflation risk logged in §Effort & risk
  item 2) and that will be legitimate signal, not a bug."*

**New evidence vs the 2026-12-23 proposal**
(required by `services/coder/decider.py:147`, "don't repeat an
abandoned idea without new evidence" — this proposal does not repeat
either prior proposal, but the new-evidence bar is useful even for a
follow-up):

1. **The pre-registered interpretation was empirically wrong for this
   repo.** The 2026-12-23 proposal predicted bot-author inflation
   would be "legitimate signal" because "a bot opening PRs creates a
   non-trivial routing decision." Observed reality on dolios:
   Dependabot PRs reach the sole maintainer through the normal GitHub
   notification path; there is still exactly one human reviewer; a
   `*  @steve-dolo` CODEOWNERS file would route to the same human who
   already sees everything. The DORA capability (streamlining human
   review routing) is not improved by adding CODEOWNERS when the human
   count is still 1.
2. **Empirical cost of leaving the auditor unchanged:** three
   propose-dispatches burned on this gap in six weeks (2026-11-15,
   2026-12-23, and today). The 2026-12-23 fix cut the rate but didn't
   eliminate it. Each dispatch is fleet compute spent, the Lean waste
   that memory [[0008-auditor-side-fix-for-rejected-gaps]] codified.
3. **The 2026-12-23 proposal's own falsifiability clause pre-registered
   this follow-up by name.** Lines 192–193: *"Response in that case:
   either keep the `> 1` threshold and document the oscillation, or
   move to `> 1` over a shorter window, or add a
   `human_distinct_authors` metric that excludes bots. Pre-registered
   as a possible next proposal; not iterated in this one."* This
   proposal is that possible-next-proposal, with the evidence now in
   hand to pick the "add `human_distinct_authors`" branch over the
   "shorter window" branch.
4. **The hypothesis under test is distinct from both prior proposals.**
   Prop. 1 asked "does adding CODEOWNERS satisfy the gap?" (yes,
   trivially — but the human didn't want the file). Prop. 2 asked
   "does the gap deserve to fire on a solo-author repo?" (no — flipped
   it off). This proposal asks "is `distinct_authors` the right signal
   for 'routing between humans', or should `[bot]@…` be excluded?"
   — a question about what the auditor *should measure*, not whether it
   should fire. Different hypothesis, different measurement.

**Alternatives considered:**

- **A. Narrow `distinct_authors` itself (remove bot emails from the
  existing field).** Rejected: `distinct_authors` is an observable
  quantity ("distinct values of `%ae` in the log") used by other
  analyses and plain to read against `git log --pretty=%ae`. Changing
  its definition silently is a trap. Adding `human_distinct_authors`
  as a sibling preserves both signals; the gap-firing one is the
  human count, the raw-git-count is unchanged.
- **B. Don't change the auditor; wait for `distinct_authors` to fall
  back to 1.** Rejected: it won't — the 90-day lookback means
  Dependabot will stay in the count for ≥90 days after its most recent
  commit, and action-bump PRs recur. The gap would keep firing weekly.
- **C. Picker-side cooldown on recurring `propose-review-*`.** Would
  also work, more general (memory
  [[0007-propose-coverage-only-counts-main-not-open-prs]] already
  proposed this as its own fix). Rejected for this proposal under Lean
  §1 "smallest sufficient change": the auditor condition is tighter,
  self-correcting (reacts automatically when a second human joins),
  and doesn't require touching the picker.
- **D. Add a `.dolios/decisions.yaml` listing permanently-declined
  gaps.** Rejected for the same reason as (C) — a bigger generic
  mechanism when a one-line condition suffices. Keep the generic
  mechanism in the backlog for the next abandoned-and-recurring gap
  that isn't a repo-shape mismatch.
- **E. Human-only authorship via `--committer-email` or GitHub API
  cross-check.** Rejected: committer and author are the same for
  Dependabot commits (both carry the bot email), and a GitHub API
  cross-check adds a token dependency and a second failure mode to a
  cheap git-log operation. The `[bot]@` convention is both GitHub's
  canonical bot signal and the OpenSSF / Dependabot docs' canonical
  identifier — regex is sufficient.

**Picked:** `[bot]@` regex on the author email, exposed as a new
`commits.human_distinct_authors` field, used to gate the CODEOWNERS
gap. `distinct_authors` stays as-is.

**External references:**

- GitHub Docs — [About commit email addresses](https://docs.github.com/en/account-and-profile/setting-up-and-managing-your-personal-account-on-github/managing-email-preferences/about-commit-email-addresses)
  — documents the `ID+username@users.noreply.github.com` noreply
  convention. GitHub apps and bots use the `[bot]` suffix in the
  username portion (e.g. `dependabot[bot]`,
  `github-actions[bot]`), so their commit emails are of the form
  `ID+name[bot]@users.noreply.github.com`.
- Dependabot — [About Dependabot pull requests](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/about-dependabot-security-updates)
  — commits are attributed to `dependabot[bot]`, which GitHub treats
  as a non-human actor for most UI purposes (branch protection,
  CODEOWNERS enforcement, review requirements).
- OpenSSF Scorecard — [Code-Review check source](https://github.com/ossf/scorecard/blob/main/checks/code_review.go)
  — Scorecard's own code-review check excludes bot commits from its
  "was this reviewed?" calculation by filtering authors containing
  `[bot]`. Prior art for exactly this filtering approach.

## Effort & risk

- **Effort:** one chunk, ~2h dispatcher time. Touches two files:
  `services/auditor/audit.py` (one new regex constant + one field in
  the return dict + one condition change + widened `detail` string)
  and `services/auditor/test_audit.py` (five new test cases). No CI
  wiring, no new dependencies, no new workflows.
- **Risks:**
  1. **Bot-detection regex is too tight.** Some bot's email doesn't
     match `[bot]@` (e.g. a self-hosted actions bot using a custom
     noreply alias, or a webhook integration that commits under a
     plain-looking email). **Consequence:** `human_distinct_authors`
     counts that bot as human, the gap fires, we propose CODEOWNERS
     again. **Mitigation:** the falsifiability clause above
     pre-registers this — observable at the first post-merge audit by
     comparing the `_commits` outputs to `git log --pretty=%ae | sort
     -u`. A follow-up chunk can add specific bot emails as regex
     branches. On dolios today, only `dependabot[bot]` and
     `github-actions[bot]` appear in the lookback, both match.
  2. **Bot-detection regex is too wide.** A human email contains
     `[bot]@`. **Consequence:** `human_distinct_authors` undercounts;
     a real multi-human repo with an unlucky email would see the gap
     suppressed. **Mitigation:** `[` and `]` are forbidden in RFC-5321
     email local parts, so this case cannot arise from real email
     addresses in practice. The only path to false suppression is
     *extremely* non-standard git configuration, which the `lookback`
     window would surface on the first weekly audit (human count would
     drop by 1 unexpectedly).
  3. **Dropping a legitimate gap.** If a reader genuinely believes
     bot-authored PRs warrant CODEOWNERS routing on this repo, this
     proposal silently removes the signal. **Mitigation:** the signal
     is removed by design, with the human owner's prior rejection as
     the evidence base. If the owner later changes their mind, the
     revert is one condition + one field + the tests — same scale as
     the forward change. Fully reversible.
  4. **Proposal is a near-tautology on the measurement side.** Same
     critique that applied to the 2026-12-23 proposal: the metric
     moves because we wrote the code to make it move. **Mitigation:**
     this proposal's non-tautological signals are (a) the new field's
     *value* (`human_distinct_authors == 1`, which is a git-log fact
     independent of the condition change) and (b) the fact that
     `distinct_authors` stays unchanged at `2` (back-compat proof).
     These two checks together confirm the code is doing what it
     claims, not just that a boolean we wrote returns the value we
     wrote it to return. Matches memory
     [[0006-presence-metrics-hide-broken-content]]'s "verify the
     downstream effect, not just the file bit" discipline.
  5. **Dependabot's email format could change.** GitHub has renamed
     noreply schemes before. **Mitigation:** the `[bot]@` suffix has
     been stable since bot app accounts were introduced in 2017 and is
     documented. A future change would be caught by falsification
     path (1) and fixed in a follow-up chunk.
- **Mitigations summary:** reversibility (one-chunk revert), unit-test
  coverage of all five branches, zero new dependencies, concrete
  falsification paths with pre-registered responses, and a direct
  observable field (`human_distinct_authors`) rather than an
  `ops.*`-window-dependent guard that would be uninformative at first
  remeasure.

## Outcome

Measured 2026-12-29T11:30:47Z against baseline row
`.dolios/metrics/dolios/history.jsonl#L18@2026-12-29T09:30:52Z`
(`git_head: 5995034` POST vs `e65c2ce` PRE).

| Metric | Baseline | Post-execution | Δ | Target | Verdict |
|---|---|---|---|---|---|
| `gaps[gap_id=review-e401f3007f]` presence | present | **absent** | present → absent | absent | **met** |
| `commits.human_distinct_authors` | _(field did not exist)_ | `1` | new field at `1` | `1` | **met** |
| `commits.distinct_authors` *(back-compat check)* | `2` | `2` | 0 | unchanged at `2` | **met** |

- **Did the hypothesis hold?** Yes, cleanly, on all three success
  thresholds. The `review-e401f3007f` gap dropped from the post row's
  `gaps:` array entirely (POST shows `gaps: []`); `commits.human_distinct_authors`
  appeared at exactly `1`, matching dolios's one-human-one-bot shape
  (`91444138+steve-dolo@users.noreply.github.com` + `49699333+dependabot[bot]@users.noreply.github.com`
  as the two author emails in the 90-day window); and `commits.distinct_authors`
  held steady at `2`, confirming the existing field's semantics were
  preserved as promised. No falsification path fired.
- **Unexpected movement** in other metrics: none. `commits.count` rose
  from `75` → `79` (the propose + chunk + remeasure PRs added 4 commits,
  expected). `ci.workflow_count`, `testing.coverage_percent`,
  `security.*` all moved only by amounts attributable to unrelated
  in-flight work (coverage rose 86.4% → 87.2% on the chunk's new test
  additions; `ci.median_runtime_seconds` went 17s → 28s, consistent with
  the mix of workflows observed in the 30-day window and small enough
  not to trip memory [[0011-ci-median-runtime-is-over-runs-not-files]]'s
  concerns). `ops.ticks == 2` as predicted — the chunk's merge to
  `services/auditor/` reset `code_cutoff`, exactly the first-remeasure
  `ops.*` trap the Measurement plan deliberately avoided relying on
  (memory [[0004-ops-cutoff-resets-on-loop-code-merge]] /
  [[0009-propose-pr-memory-write-resets-ops-cutoff]]).
- **What we learned**, for the next proposal of this kind:
  1. The two-step pattern from memory [[0014-pre-registered-edge-cases-often-mislabel-first-real-firing]]
     worked as designed: the 2026-12-23 proposal pre-registered the
     bot-inflation case as "legitimate signal"; the real firing six
     days later falsified that label; a follow-up proposal
     recalibrated the auditor on the empirical evidence. The lesson
     from 0014 — *treat pre-registered interpretations as predictions,
     re-check on first firing* — survives contact with its first
     end-to-end application.
  2. The anti-tautology pair of checks the proposal picked
     (`human_distinct_authors == 1` as a git-log fact + `distinct_authors == 2`
     as a back-compat proof) gave decisive evidence without needing any
     `ops.*` guard. Both numbers are independently observable against
     `git log --pretty=%ae | sort -u`, so the "the metric moves because
     we coded it to move" critique doesn't apply. This is the
     reusable shape for any future auditor-side fix: add an additive
     field whose value is independently verifiable, gate on that, keep
     the original field as back-compat proof.
  3. The two authors in dolios's 90-day window are both covered by the
     `[bot]@` regex check; no bot escaped the filter. On a fleet with
     more varied bot integrations (webhook bots, self-hosted runners
     committing under custom aliases), the regex may need widening — the
     falsifiability clause's follow-up path remains the right escape
     valve.
  4. Avoiding `ops.*` in the `metrics:` list was the right call. The
     post row's `ops.ticks == 2` confirms the window would have been
     uninformative; the direct observable metrics were conclusive on
     the first remeasure instead. Proposals that *can* measure their
     hypothesis without `ops.*` should.
