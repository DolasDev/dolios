# Local-model shadow-mode results

Running record of what each shadow-mode run tells us about whether the
local model on `dolo-llm` is worth keeping, and for what. The
proposal's `Outcome` section distills this file after chunk 4; each
chunk's run appends its own section below.

The bar from the proposal (`proposals/dolios/2026-12-22-local-model-utilization.md`):
*at least one task type reaches ≥ 90 % agreement, p50 latency ≤ 60 s,
and ≥ 95 % availability.*

---

## Run 1 — `qwen3.6:35b-a3b` @ Q4_K_M · 2026-12-26

### Setup

| Field | Value |
|---|---|
| Model | `qwen3.6:35b-a3b` (Q4_K_M, ~24 GB) |
| Host | `dolo-llm` (RTX 3060, 12 GB) — most experts in RAM |
| Ollama version | 0.23.1 |
| Eval set | `eval_set.jsonl` — 28 `pr_review`, 8 `proposal_decision`, 8 `failure_triage` (n=44) |
| Per-call timeout | 600 s |
| Harness | `services/localmodel/bench.py` · temperature=0.2, stream off |
| Scorer | `services/localmodel/agreement.py` (deterministic, offline) |
| Re-run | The 8 `proposal_decision` entries were re-run on 2026-12-27 with corrected prompts (see below) |
| Raw results | [`results-qwen3.6-35b-a3b-2026-12-26.json`](results-qwen3.6-35b-a3b-2026-12-26.json) |
| Agreement scorecard | [`agreement-qwen3.6-35b-a3b-2026-12-26.json`](agreement-qwen3.6-35b-a3b-2026-12-26.json) |

### Throughput (proposal metrics other than agreement)

| Metric | Value | Bar | Verdict |
|---|---|---|---|
| availability_pct | **100.0 %** (44/44) | ≥ 95 % | ✅ pass |
| latency p50 | **183.5 s** | ≤ 60 s | ❌ fail by 3.1× |
| latency p90 | 271.8 s | — | — |
| latency max | 515.2 s | — | — |
| tokens/s p50 | 9.0 | — | — |

No errors, no timeouts. The RTX 3060 served the 35B MoE at a steady
9 tok/s with the experts streaming in from system RAM — the harness's
10-min per-call timeout never tripped, though the longest call took
~8.6 min.

The run took ≈ 2.4 h wall-clock. The hermes chat agent shares this GPU,
so a live deployment of the current model would stall one side while
the other is working; the proposal's single-tenant-GPU note (see
`MODEL_OPTIONS.md`) is binding.

### Agreement vs the recorded decisions

**Agreement on this eval set is not evidence that the model can do these
jobs.** It scores the same as a trivial baseline that approves everything
and answers triage by repeating the prompt back.

| Task type | n | Model | Trivial baseline | Bar (≥ 90 %) |
|---|---|---|---|---|
| `pr_review`          | 28 | 28 (100 %)  | 28 (100 %)  | met, but uninformative |
| `proposal_decision`  |  8 |  7 (87.5 %) |  7 (87.5 %) | ❌ missed |
| `failure_triage`     |  8 |  8 (100 %)  |  8 (100 %)  | met, but uninformative |
| **Overall**          | 44 | 43 (97.7 %) | 43 (97.7 %) | — |

`agreement.py` now reports this baseline (`trivial_baseline`) in every
scorecard. All 44 answers were valid JSON of the right shape.

### The one disagreement

`proposal-decision-2026-11-15-add-codeowners`: the model approved; the
human abandoned it. The recorded reason is only that the user asked for it
to be rejected, so the prompt gave no way to know that. It is a miss, but
weak evidence of bad judgement.

### Correction: the first proposal answers were contaminated

The first run scored 8/8 on proposals, but those prompts showed events from
after the decision:

- Other proposals appeared in their current state. The CODEOWNERS prompt
  included the outcome of a later proposal that made it obsolete. The model
  cited that and answered `abandon`. With it removed, the model approves.
- The gitleaks and Dependabot proposals included amendments added on or
  after approval.

`build_eval_set.py` now rewinds every proposal to the day of the decision.
All 8 prompts were rebuilt and re-run, and the new answers replace the old
ones in the results file (see its `reruns` field). The PR-review and triage
entries are from the original run.

### Why the eval set can't tell models apart

1. **`pr_review` has no rejections.** All 28 recorded reviews are `approve`.
2. **`proposal_decision` has one rejection in 8**, and its reason isn't in
   the prompt.
3. **`failure_triage` scoring is too lenient.** One shared word is enough,
   and generic words such as `git` count. The keyword rule was also loosened
   (to split `merge_error`) after seeing this run's one triage miss.
4. **PRINCIPLES.md in the proposal prompts is today's version**, so some
   hindsight remains there.

The triage labels read sensibly ("oauth access token expired", "dirty
working tree"), but nobody has graded them against a real standard.

The daily-report summary task has no recorded answers to compare with, so
it was not tested.

### Interpretation

- **Speed: fails.** Median 183.5 s against a 60 s target, and every task
  type misses it. This result is solid.
- **Availability: passes** at 100 %.
- **Agreement: inconclusive.** Nothing here shows the model can or can't do
  these jobs.

The current model therefore misses the proposal's bar on speed alone.
Smaller models can be compared on speed with this eval set, but **not on
quality**. Before the decision record relies on agreement, the set needs PRs
and proposals that deserve rejection (for example, with planted defects) and
stricter triage scoring. A candidate should have to beat the trivial
baseline, not just reach 90 %.

### Reproduction

```sh
# Full ~2.5h benchmark run against dolo-llm
python3 services/localmodel/bench.py \
  --eval-set docs/experiments/local-model/eval_set.jsonl \
  --model    qwen3.6:35b-a3b \
  --timeout-s 600 \
  --out      docs/experiments/local-model/results-qwen3.6-35b-a3b-$(date -u +%F).json

# (On 2026-12-27 only the 8 proposal_decision entries were re-run this way.)

# Offline scoring — no model call, replays the saved responses
python3 services/localmodel/agreement.py \
  --results   docs/experiments/local-model/results-qwen3.6-35b-a3b-2026-12-26.json \
  --eval-set  docs/experiments/local-model/eval_set.jsonl \
  --out       docs/experiments/local-model/agreement-qwen3.6-35b-a3b-2026-12-26.json
```
