---
name: watchdog-alerts-dont-shorten-mttr-on-their-own
description: The loop watchdog's "notice and page" model solves the "nobody told" problem but not the "nobody acted" one — a 5.5-day no-refreshToken outage ran through the reflect window despite the watchdog being built for exactly this class
metadata:
  type: feedback
---

# The watchdog pages, but pages alone don't close a dead-loop outage

## The rule

For any failure class where the fix must travel outside the loop's own
path (OAuth credentials, cron env, git push creds, networking), **assume
a page can go unseen for days**. Design the response as *page AND
reduce the cost of being-paged-and-not-acted-on*, not *page and trust
the human*. The simplest knob: stop the cron from accumulating
identical fault-ticks past the first detection, and/or try a cheap
self-repair before paging.

## Why

Over the 7-day reflect window ending 2026-12-23, the loop produced 162
ticks. **108 of them (67%) were identical fault-holds** with
`gate_reason: "capacity gate holds: gate check failed: no refreshToken
in /opt/data/.claude/.credentials.json; cannot refresh"`, running every
30 min from 2026-12-16T03:00 through 2026-12-21T11:30 — a 128.5-hour
silent outage. The loop produced zero proposals, zero chunks, zero
remeasures, and zero audits for 5.5 consecutive days.

This was not a watchdog-missing-a-signal problem. `services/coder/watchdog.py`
exists *exactly* for this class and its docstring literally names a
2026-06-10→11-14 token-expiry outage ("2,821 identical failures,
nobody told") as its origin story. The reason-text carries no neutral
pacing markers (`"pace target"`, `"budget exhausted"`, `"at cap"`,
`"used >="`), so `failure_signature` would have returned a stable
`"hold: ..."` key, and the `repeat` check (REPEAT_N=3) would have
fired within the first 90 minutes. The watchdog *was* told. Something
downstream of the page — Matrix room unmonitored over the mid-month,
Matrix creds expired on the watchdog cron too, the human saw the first
page and deferred — kept the outage alive.

Supporting evidence from the same window:

- `.dolios/watchdog-state.json` currently shows `"active": {}` with
  `updated: 2026-12-23T10:33Z`, consistent with the loop being
  healthy again post-recovery but telling us nothing about whether
  pages fired during the outage.
- The gate error message points at a path (`/opt/data/.claude/.credentials.json`)
  but doesn't name the recovery action. A human reading the matrix
  alert cold needs to know "`claude login` on the host, or restore
  from `credentials.json.bak`" — that hint lives nowhere in the
  tick-log output.
- `usage_gate.py:156` *does* try to preserve the refresh token on
  rotation (`resp.get("refresh_token", refresh)`), and the refresh
  path backs up to `credentials.json.bak` before overwriting. So the
  `.bak` file is an available self-repair surface the gate never
  consults on the way back up.
- Even post-outage, the loop fumbled: at 2026-12-23T04:00 and 04:30
  two consecutive ticks logged `sync_error: HEAD is 'auto/coder/dolios-2026-12-22-local-model-utilization-chunk-1', not 'main'`.
  The over-budget chunk-1 dispatch ($7.26, `over_run_budget: true`)
  left the working tree on a chunk branch, and the next tick's
  sync step refused to proceed. The branch-reset guard behaved
  correctly, but the outcome is the same shape: the loop sat
  paused, waiting for a human who already wasn't paying attention.

The common theme: **the loop's health model is "run → log → hope the
log reaches someone."** When the log does reach someone and they act
promptly, MTTR is short. When it doesn't, there's no backoff, no
auto-mute of the useless 30-min tick, and no attempt at the obvious
cheap recovery. 108 identical rows is the record of that assumption
failing.

## How to apply

- **When writing an auto-coder proposal that touches the capacity
  gate, dispatcher boot, or watchdog**, explicitly consider the
  "watchdog pages, nobody acts" case. First-order options in rough
  cost order:
    1. **Self-repair on `no refreshToken`**: if `credentials.json`
       has no refresh token but `credentials.json.bak` does, retry
       with the backup once per outage before failing closed. Any
       success writes a clean `.json` and `.bak`; any failure
       continues to the normal gate-hold path. This is the only
       recovery for this specific failure that doesn't need a
       human — and the data is already on disk.
    2. **Pause the cron on N consecutive identical fault-holds.**
       A separate systemd timer / script could consult the
       watchdog state and skip the next tick if the top active
       finding is a `repeat:` key older than ~2h. Stops the
       pointless ticking and the log-volume pollution; a manual
       recovery (fix creds, flip a `.dolios/paused` file,
       whatever) resumes normal cadence.
    3. **Attach a one-liner remediation hint to each known gate
       error string.** The `"no refreshToken"` branch in
       `usage_gate.py:132` should raise with the recovery
       instructions inline so Matrix alert readers see them
       without digging.
    4. **Second-channel escalation on a long-active finding.** If
       a watchdog finding has been active for > N hours, emit the
       re-alert to a louder channel (SMS, email, PagerDuty).
       Heaviest fix; appropriate only if the first three above
       don't bring MTTR down enough.
- **When drafting ANY proposal that lists `ops.ticks` as part of
  its evidence** (or that depends on tick cadence for its guards
  — see [[0004-ops-cutoff-resets-on-loop-code-merge]] and
  [[0009-propose-pr-memory-write-resets-ops-cutoff]]), bear in
  mind that the tick stream can have multi-day holes of fault-only
  rows. A proposal that assumes "N ticks happened in the lookback
  window" can be trivially wrong if an outage overlapped the
  window. The inconclusive-floor pattern memory 0004 recommended
  for `ops.*` metrics should also treat a long run of fault-holds
  as uninformative, not just a short post-cutoff window.
- **When reviewing a remeasure Outcome** whose window straddled a
  known outage: check `grep -c '"kind": "hold"'
  .dolios/tick-log.jsonl` over the window before trusting the
  shape of the data. A 108-hold week is a very different signal
  from a 108-execute week.

## When NOT to apply this

- **Watchdog alert-storm concerns.** If the recovery heuristic is
  itself buggy (e.g. `.bak` is also empty, or the fault-count
  threshold trips during legitimate pacing), the self-repair path
  must fail closed back to the current behavior. Don't turn a
  "nobody acts for 5 days" outage into a "the loop silently
  corrupted its own credentials file" outage.
- **Classes outside the dead-loop family.** Fault-holds about
  budget / pacing / cap-hit *are* the gate doing its job; those
  resolve themselves on the next window and should keep today's
  behaviour. The `_NEUTRAL_HOLD_MARKERS` carve-out in
  `watchdog.py:74` is the right discrimination line — apply the
  self-repair/pause logic only to signatures that get a non-null
  `failure_signature`.

## Apply to

- The next proposal that touches `services/usage-gate/usage_gate.py`
  or `services/coder/watchdog.py`. Both were explicitly built for
  this class and both leave the "pages-but-nobody-acted" tail
  uncovered.
- Any future ops.*-gated proposal whose Measurement plan declares
  a `ticks >= N` floor: the floor should additionally exclude
  windows dominated by fault-holds, not just short post-cutoff
  windows. Chains with [[0004-ops-cutoff-resets-on-loop-code-merge]]
  and [[0009-propose-pr-memory-write-resets-ops-cutoff]].
- Human reviewers triaging the weekly daily-report: when a
  "N problems, 1× hold (not pacing, a fault): ..." line appears,
  check wall-clock duration before dismissing. The daily report
  classifies the fault correctly (see
  `services/coder/test_report.py:61-67`) — treat the "1×" count
  as "has happened at least once", not "happened once."

Related:

- [[0004-ops-cutoff-resets-on-loop-code-merge]] and
  [[0009-propose-pr-memory-write-resets-ops-cutoff]] — same
  family of "a long tail of fault-holds or near-zero ticks makes
  ops-metric guards structurally uninformative." Those memories
  focus on the metric side; this one focuses on the fault side of
  the same gap.
- [[0007-propose-coverage-only-counts-main-not-open-prs]] — same
  pattern of "a subsystem was built right but its observation
  horizon is narrower than the problem." Picker treats branches
  as invisible; watchdog treats unread alerts as acted-on.
- The watchdog's own origin incident (2026-06-10→11-14, 2,821
  identical holds) was the first-hand teacher of this lesson;
  this memory is the "the fix didn't fully take" rerun.
