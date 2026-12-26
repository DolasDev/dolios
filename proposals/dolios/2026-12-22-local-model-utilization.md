---
id:     dolios/2026-12-22-local-model-utilization
status: approved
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
done:      null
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
- [ ] **Shadow-mode trial: current model** (needs-bench) — the benchmark has already run in the background: copy the result that `python3 services/localmodel/job.py status` names from `.dolios/bench/` into `docs/experiments/local-model/`, and do not run the harness yourself. Compare `qwen3.6:35b-a3b` with Claude's recorded decisions on each task type (PR review, proposal decision, failure triage, daily-report summary). Record agreement per task type and explain the disagreements in `docs/experiments/local-model/results.md`.
- [ ] **Pick candidates that fit in VRAM** — add 1–2 models that fit entirely in 12 GB (for example an 8B–14B instruct or coder model at Q4) to `docs/experiments/local-model/bench_models.txt`, and record why in `results.md`. Pick candidates from current evidence, not habit. The background job pulls and benchmarks them; do not run the harness yourself.
- [ ] **Shadow-mode trial: candidates** (needs-bench) — copy the finished results that `python3 services/localmodel/job.py status` names from `.dolios/bench/` into `docs/experiments/local-model/`, and add a comparison table to `results.md`.
- [ ] **Decision record + rollout** — write `docs/adr/NNNN-local-model-role.md` recommending exactly one of: (a) adopt model X for role Y, first in shadow mode with live logging of agreement and latency; (b) keep chat-only; (c) retire the local model. Update `MODEL_OPTIONS.md` and `employees/autonomous-coder/config.yaml` to match. If the answer is (a), wire the role in behind a config flag that defaults to shadow mode.

## Measurement plan

- **Metrics to watch:** the four above. `availability_pct` is a guard: a
  model that's often unreachable can't take on a role, however accurate.
- **Sampling cadence:** once per chunk. Each chunk re-runs the harness.
- **Success threshold:** some task type reaches ≥ 90 % agreement, p50 ≤ 60 s
  and ≥ 95 % availability.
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

> TBD — appended after the re-measure step.
