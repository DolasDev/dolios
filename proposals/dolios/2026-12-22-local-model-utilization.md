---
id:     dolios/2026-12-22-local-model-utilization
status: done
priority: high                # picker works high-priority proposals first
repo:   dolios
audit:  n/a — human-directed strategic priority (see PRINCIPLES.md)
gap_ids: []
metrics:
  - local_model.decision_agreement_pct     # vs Claude on the same task
  - local_model.p50_latency_s
  - local_model.claude_calls_offloaded_per_day
  - local_model.availability_pct           # guard
frameworks:
  - "Lean: Eliminate waste"
  - "DORA: Monitoring and observability"
pitch: >-
  Find out, with measurements, whether the RTX 3060 local model is worth
  keeping and what job it does best. The loop builds a small benchmark from
  its own real past work, compares the local model with Claude in shadow mode,
  and ends with a written recommendation: adopt it for a specific role, swap
  the model, or retire it.
opened:    2026-12-22
approved:  2026-12-22
done:      2026-12-29
---

# Find the best use of the local model on the RTX 3060 (if any)

> **Decision (human, 2026-12-22): approved.** Set as the loop's top strategic
> priority in `PRINCIPLES.md`. "Retire the local model" is an acceptable
> outcome if the evidence points there.

## Hypothesis

> At least one recurring task in the loop can be done by a local model on
> `dolo-llm` (RTX 3060, 12 GB VRAM) with **≥ 90 % agreement** with Claude on
> the same inputs, **p50 latency ≤ 60 s**, and **≥ 95 % availability**. If so,
> moving it there frees subscription capacity for engineering work. If no task
> clears that bar for any model that fits the hardware, the local model costs
> more than it returns and should be retired.

## Audit citation

- **Audit row:** none. This is a human-directed priority, not an audit gap.
- **Context:** today the local model (`qwen3.6:35b-a3b`, Q4_K_M, ~24 GB) only
  serves the hermes chat agent. `tick.py` deliberately took it out of
  orchestration, and the nightly cron runs with `--no-agent`. The 35B MoE
  doesn't fit in 12 GB of VRAM, so most of its experts run from system RAM.
  `MODEL_OPTIONS.md` has the sizing notes.

## Baseline

| Metric | Current | Source |
|---|---|---|
| `local_model.decision_agreement_pct` | not measured | to be set up in chunk 1 |
| `local_model.p50_latency_s` | not measured | chunk 1 |
| `local_model.claude_calls_offloaded_per_day` | 0 | the loop makes no local-model calls today |
| `local_model.availability_pct` | not measured | chunk 1 |

## Intervention

- [x] **Benchmark harness + baseline** — add `services/localmodel/bench.py`, which runs a fixed eval set against any Ollama model over its HTTP API (`http://dolo-llm:11434`) and records latency, tokens/s, errors and availability. Build the eval set from the loop's own history: PR review decisions in `.dolios/tick-log.jsonl` (`review_decision`/`review_reasoning`), proposal decisions (`Decision (...)` notes under `proposals/`), and tick-failure triage. Commit the eval set and the first results for `qwen3.6:35b-a3b` under `docs/experiments/local-model/`, with unit tests that use a fake HTTP client.
- [x] **Shadow-mode trial: current model** — use the harness to compare `qwen3.6:35b-a3b` with Claude's recorded decisions on each task type (PR review, proposal decision, failure triage, daily-report summary). Record agreement per task type and explain the disagreements in `docs/experiments/local-model/results.md`.
- [x] **Pick candidates that fit in VRAM** — add 1–2 models that fit entirely in 12 GB (for example an 8B–14B instruct or coder model at Q4) to `docs/experiments/local-model/bench_models.txt`, and record why in `results.md`. Pick candidates from current evidence, not habit. The background job pulls and benchmarks them; do not run the harness yourself.
- [x] **Shadow-mode trial: candidates** (needs-bench) — copy the finished results that `python3 services/localmodel/job.py status` names from `.dolios/bench/` into `docs/experiments/local-model/`, and add a comparison table to `results.md`.
- [x] **Decision record + rollout** — write `docs/adr/NNNN-local-model-role.md` recommending exactly one of: (a) adopt model X for role Y, first in shadow mode with live logging of agreement and latency; (b) keep chat-only; (c) retire the local model. Update `MODEL_OPTIONS.md` and `employees/autonomous-coder/config.yaml` to match. If the answer is (a), wire the role in behind a config flag that defaults to shadow mode.

## Measurement plan

- **Metrics to watch:** the four above. `availability_pct` is a guard: a
  model that's often unreachable can't take on a role, however accurate.
- **Sampling cadence:** once per chunk. Each chunk re-runs the harness.
- **Success threshold:** some task type reaches ≥ 90 % agreement, p50 ≤ 60 s
  and ≥ 95 % availability. For PR reviews and proposal decisions, agreement
  means `balanced_pct` (2026-12-28: plain agreement passes a model that
  approves everything).
- **When to call it:** after the last chunk, the remeasure step fills in the Outcome
  section from the committed result files.
- **What would falsify it:** no model that fits the hardware clears the bar
  on any task type. Then (c) is the right call, and recording that is a
  success for the experiment.

## Research / prior art

- `MODEL_OPTIONS.md` (this repo) covers sizing and samplers for the current
  model.
- `.claude/skills/local-llm-stack/SKILL.md` describes how to size candidate
  models for this machine's VRAM.
- The candidate chunk should cite current model cards and benchmarks for whatever
  candidates it picks.

## Effort & risk

- **Effort:** 5 PRs, about 1–2 nights of loop time.
- **Risk:** benchmark runs could compete for the GPU with the hermes chat
  agent. **Mitigation:** run the evals sequentially with a timeout per call,
  and skip the run if `dolo-llm` is unreachable instead of failing the tick.
- **Risk:** the eval set is small and drawn from the loop's own history, so
  the results may not generalize. **Mitigation:** report the sample size next
  to every number and treat results as directional until n ≥ 30 per task type.

## Outcome

| Metric | PRE | POST | Δ | Verdict |
|---|---|---|---|---|
| `local_model.decision_agreement_pct` | not measured | **100 % (8/8)** on `failure_triage` with `qwen3:14b`. All other cells missed the 90 % bar — best off-task cells were `pr_review` 70.0 % balanced (`qwen3.6:35b-a3b`, run 2) and `proposal_decision` 66.7 % balanced (same). Both 14 B dense candidates sat at 50–63 % balanced on review/decision because they approve almost everything (see [results.md Run 3](../../docs/experiments/local-model/results.md)). | one task type crossed 90 %, two did not | **partial** — hypothesis met on `failure_triage` only; falsified on `pr_review` and `proposal_decision` |
| `local_model.p50_latency_s` | not measured | `qwen3:14b` on `failure_triage`: **59.0 s** (meets the 60 s bar). Same model overall p50 93.3 s. `qwen2.5-coder:14b` on `failure_triage`: 2.3 s. `qwen3.6:35b-a3b` overall p50 186.7 s (run 2). | ≤ 60 s is reachable on the triage cell only | **partial** — bar met on the one cell that also met agreement |
| `local_model.claude_calls_offloaded_per_day` | 0 | **0** — ADR 0001 picks shadow mode (log alongside the deterministic path, do not change behavior). Promotion to `on` is gated on shadow data at n ≥ 30 and a separate ADR. | 0 → 0 | **unchanged by design** — shadow mode never offloads; the next proposal can |
| `local_model.availability_pct` (guard) | not measured | **100 %** (53/53) for both 14 B candidates; **96.2 %** (51/53) for `qwen3.6:35b-a3b` in run 2. All three models comfortably clear the 95 % bar. | ≥ 95 % satisfied for every candidate tested | **met** — guard not violated |

### Did the hypothesis hold?

**Partially.** The hypothesis required at least one recurring task type to
reach ≥ 90 % agreement, ≤ 60 s p50 latency, and ≥ 95 % availability on
hardware that fits the RTX 3060. **`qwen3:14b` on `failure_triage`
crossed all three bars simultaneously** (100 % / 59.0 s / 100 %), so
option (c) "retire" is off the table. But the pass sits at **n = 8**, below
the proposal's own "treat as directional until n ≥ 30 per task type"
caveat. `pr_review` and `proposal_decision` were falsified: no candidate
cleared the quality bar and the gap to 90 % is ≥ 20 points on balanced
agreement — a dense 14 B isn't closing that with prompt tuning. ADR 0001
reflects both halves honestly: adopt `qwen3:14b` for triage in **shadow
mode**, flag defaults to `shadow`, promotion blocked until shadow data at
n ≥ 30 is scored in a follow-up ADR.

### Unexpected movement

- **14 B candidates have a strong approve-everything bias on review tasks.**
  Both `qwen2.5-coder:14b` (1/15 bad PRs blocked) and `qwen3:14b` (4/15)
  landed close to the trivial baseline on PR review, and both approved
  every bad proposal. The coder-tuned model was *worse* at catching
  engineering smells (password-in-README, `git reset --hard`, ignored
  checksum) than the general-instruct — it treated the planted defects as
  text, not as code review.
- **Latency is bounded by RTX 3060 memory bandwidth, not parameter count.**
  tokens/s p50 for the 35 B MoE (~9), `qwen3:14b` (7.4), and
  `qwen2.5-coder:14b` (5.0) are in the same order of magnitude; the
  14 B win is that they emit fewer tokens per answer, not that they run
  materially faster per token. This changes how the next "faster model"
  pick should be sized — total answer length matters as much as weights.
- **The `claude_calls_offloaded_per_day` metric is a trailing indicator
  that the final chunk by design leaves at zero.** ADR 0001's rollout step
  3 (promote-or-retire after n ≥ 30 shadow records) is where this metric
  can actually move. Any future reader of this proposal who sees "0 → 0"
  and concludes "no value delivered" should instead read "value is
  pending a follow-up ADR with evidence."

### What we learned

- **A measurement-first proposal with an explicit bar is willing to return
  a null result on 2 of 3 task types, and the proposal format survives that
  honestly** — this is exactly the mission statement's "null and negative
  results are outcomes." `pr_review` and `proposal_decision` are now
  evidence-settled on this hardware and these candidates; later proposals
  that revisit them need new evidence (bigger model that fits, prompt
  strategy, different family) rather than relitigation.
- **`balanced_pct` (adopted mid-experiment on 2026-12-28) is what stopped
  the approve-everything baseline from passing trivially.** Run 1's old
  scorer awarded 97.7 % overall to a model whose answers were
  indistinguishable from the trivial baseline on the same set. The
  rescoring exposed the real quality signal. Any future agreement-style
  metric in this fleet should be defined in `balanced_pct`-equivalent
  terms from the start, not plain agreement.
- **The RTX 3060 can host a dense 14 B fully in VRAM**, which eliminates
  the RAM-spill latency tax that dominated the 35 B MoE's p50. The right
  mental model for "what fits on this box" is "largest dense model whose
  Q4 weights + KV cache stay inside 12 GB," not "largest total parameter
  count." `MODEL_OPTIONS.md` already captured this rule; the experiment
  confirmed it empirically.
- **Shadow mode is the right exit from a partial-pass experiment.** The
  one positive cell (`failure_triage` / `qwen3:14b`) could neither be
  trusted at n = 8 nor discarded. Shadow mode continues the measurement
  under production distribution without risking any user-visible change
  — a reversible instrument, not a decision.

### What this does NOT answer

- Whether a larger model that fits in VRAM (a hypothetical 20–24 B at a
  tighter quant, or a Q5/Q6 of a smaller base) would close the review
  quality gap. The two 14 Bs tested are a sample of two, not a scan of
  the capable-on-12-GB frontier.
- Whether the triage cell's n = 8 pass holds under production
  distribution. ADR 0001 explicitly defers that question to a follow-up
  proposal that reads the shadow log at n ≥ 30.
- Whether prompt / thinking-budget tuning on `qwen3:14b` shrinks the
  review quality gap. Run 3 used Ollama defaults; thinking-mode was not
  exercised. A cheap follow-up experiment, deferred.
