# ADR 0001 — Role for the RTX 3060 local model

- **Status:** accepted
- **Date:** 2026-12-29
- **Proposal:** [`proposals/dolios/2026-12-22-local-model-utilization.md`](../../proposals/dolios/2026-12-22-local-model-utilization.md)
- **Evidence:** [`docs/experiments/local-model/results.md`](../experiments/local-model/results.md)

## Decision

**Adopt `qwen3:14b` for the `failure_triage` role, in shadow mode, behind a
config flag.** The flag defaults to shadow (log alongside the deterministic
path, do not change behavior). Promotion to `on` requires a separate ADR that
cites shadow-mode data at `n ≥ 30` failing ticks.

The local model continues to serve the hermes chat agent as it does today.
Nothing in the autonomous loop reads the model's output for `pr_review` or
`proposal_decision`; those task types stay on Claude.

## Options considered

The proposal pinned three:

- **(a) Adopt model X for role Y, first in shadow mode with live logging of
  agreement and latency** — chosen, see "Why (a)" below.
- **(b) Keep chat-only** — status quo. Rejected because we have one positive
  signal (`qwen3:14b` on `failure_triage`) that is cheap to confirm or refute,
  and dropping it would mean throwing away a measurement rather than finishing
  the experiment.
- **(c) Retire the local model entirely** — rejected for the same reason
  plus the hermes chat agent would also lose its backend. The chat agent's
  value isn't in scope for this experiment and nothing in the data argues for
  pulling it.

## Why (a): `qwen3:14b` on `failure_triage`

The bar from the proposal: at least one task type at ≥ 90 % agreement,
p50 latency ≤ 60 s, availability ≥ 95 %. Across runs 2 and 3 of the harness,
one cell cleared all three bars:

| Model | Task type | Agreement | p50 latency | Availability |
|---|---|---|---|---|
| `qwen3.6:35b-a3b` | `pr_review` | 70.0 % ❌ | 186.7 s ❌ | 96.2 % ✅ |
| `qwen3.6:35b-a3b` | `proposal_decision` | 66.7 % ❌ | 320.9 s ❌ | 96.2 % ✅ |
| `qwen3.6:35b-a3b` | `failure_triage` | 87.5 % ❌ | 141.5 s ❌ | 96.2 % ✅ |
| `qwen2.5-coder:14b` | `pr_review` | 53.3 % ❌ | 61.7 s ❌ | 100 % ✅ |
| `qwen2.5-coder:14b` | `proposal_decision` | 50.0 % ❌ | 75.1 s ❌ | 100 % ✅ |
| `qwen2.5-coder:14b` | `failure_triage` | 87.5 % ❌ | 2.3 s ✅ | 100 % ✅ |
| `qwen3:14b` | `pr_review` | 63.3 % ❌ | 90.5 s ❌ | 100 % ✅ |
| `qwen3:14b` | `proposal_decision` | 50.0 % ❌ | 135.3 s ❌ | 100 % ✅ |
| `qwen3:14b` | **`failure_triage`** | **100 % (8/8)** ✅ | **59.0 s** ✅ | **100 %** ✅ |

No model clears the bar on `pr_review` or `proposal_decision`, and the gap is
wide (≥ 20 points on balanced agreement) — a dense 14 B isn't going to close
it with prompt tuning. Those two task types stay on Claude; the shadow-mode
flag is scoped to triage only.

## Why shadow mode, not "on"

The one pass is at **n = 8**, which `docs/experiments/local-model/results.md`
flags: *"The decision record should treat the triage pass as a signal to
collect more triage cases before wiring up a role, not as a cleared bar."*
The proposal's own caveat says to "treat results as directional until n ≥ 30
per task type." Shadow mode is the way to collect those additional cases
under production conditions without changing any user-visible output.

Additional reasons to start in shadow:

- The eval set's triage cases come from distinct `watchdog.failure_signature`
  rows observed in the loop's history, and the rubrics in
  `docs/experiments/local-model/planted_cases.py` were written *after* seeing
  run 1's answers. That's a known limit on the quality signal.
- The oracle in production isn't the same oracle as in the eval set. In the
  eval set, correctness is a regex match against the rubric. In production,
  the deterministic `failure_signature` returns a dedup key (a truncated error
  line), not a human-readable label — so what shadow mode compares is "LLM
  label vs. deterministic signature", two different outputs for the same row.
  The signal we care about is: does the LLM reliably name the same root cause
  the deterministic signature already groups by?
- `qwen3:14b`'s **overall** p50 latency is 93.3 s — only the per-task
  `failure_triage` p50 meets the bar. Shadow mode measures the real
  distribution under the real workload, not just the planted eval.

## What rollout looks like

1. **This chunk (5):** flag added to
   `employees/autonomous-coder/config.yaml` under `local_model_shadow:`,
   defaulting to `mode: shadow`. A new module
   `services/localmodel/shadow_triage.py` reads the flag and, when `mode` is
   not `off`, calls `qwen3:14b` on each failing tick row and appends a record
   to `.dolios/shadow-triage.jsonl` (host-local, gitignored). A CLI entry
   point lets the host run it on a cron alongside the watchdog; a unit test
   covers the logging path with a fake HTTP client. No existing code paths
   are modified; nothing fails if `dolo-llm` is unreachable.
2. **Collect data.** The shadow log accumulates one record per failing tick.
   We need ≥ 30 records across distinct failure signatures.
3. **Promote or retire.** Once n ≥ 30, a follow-up proposal scores the
   shadow log (keyword overlap between the LLM label and the deterministic
   signature; human spot-check on a sample) and writes ADR 0002 with one of:
   - promote to `mode: on` (replace the deterministic signature in the daily
     report's "Problems & holds" section with the LLM label),
   - keep `mode: shadow` indefinitely as a diagnostic aid,
   - or retire the local-model role entirely (chat-only remains).

## Principles this rests on

- **Reversibility (PRINCIPLES.md §8):** shadow mode changes no user-visible
  output. Flipping `mode: off` restores today's exact behavior.
- **Observability (§5):** the shadow log *is* the measurement that lets
  ADR 0002 be evidence-based. Without it the n = 8 pass would stay as the
  last word, which is below our own directional threshold.
- **Prefer evidence over opinion (Mission):** option (b) throws away a real
  positive signal; option (c) does the same and also removes the hermes chat
  agent for no measured reason. (a) is the cheapest path to a durable
  decision.
- **Small batches (§1):** this ADR wires in the flag and the shadow path and
  nothing else. Promotion is a separate PR.

## What would reverse this ADR

- Shadow data at n ≥ 30 shows < 90 % label agreement with the deterministic
  signature, or availability drops below 95 % over a two-week window →
  write ADR 0002 that retires the role and sets `mode: off`.
- `dolo-llm` becomes needed for something else entirely (model swap, GPU
  reclaimed) → `mode: off` by host config, no ADR needed.

## Updates to supporting files (this chunk)

- `MODEL_OPTIONS.md`: a "Roles the local model plays" section pointing at this
  ADR.
- `employees/autonomous-coder/config.yaml`: the `local_model_shadow:` block
  with `mode: shadow`.
- `services/localmodel/shadow_triage.py` + test: the shadow-mode code path.
- `.gitignore`: `.dolios/shadow-triage.jsonl` (host-local log).
