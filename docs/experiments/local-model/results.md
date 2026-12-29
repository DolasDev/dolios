# Local-model shadow-mode results

Running record of what each shadow-mode run tells us about whether the
local model on `dolo-llm` is worth keeping, and for what. The
proposal's `Outcome` section distills this file after chunk 4; each
chunk's run appends its own section below.

The bar from the proposal (`proposals/dolios/2026-12-22-local-model-utilization.md`):
*at least one task type reaches ≥ 90 % agreement, p50 latency ≤ 60 s,
and ≥ 95 % availability.*

For PR reviews and proposal decisions, agreement means `balanced_pct`: the
average of "good cases approved" and "bad cases blocked" (changed 2026-12-28).

---

## Candidate picks · 2026-12-29

Two models added to [`bench_models.txt`](bench_models.txt) for the next shadow-mode
run. The background job (`services/localmodel/job.py`) pulls and benchmarks them;
chunk 4 ingests the committed results.

| Model | Size | Q4_K_M weights | Fits 12 GB VRAM? |
|---|---|---|---|
| `qwen2.5-coder:14b` | 14 B dense | ~9.0 GB (Ollama default quant) | yes, with ~2–3 GB for KV cache |
| `qwen3:14b` | 14 B dense | ~9.3 GB (Ollama default quant) | yes, with ~2–3 GB for KV cache |

Fit math: `weights_GB ≈ params_B × bpw/8`, Q4_K_M ≈ 4.8 bpw, so 14 B × 4.8/8 ≈
8.4 GB — Ollama's packaged sizes agree. Both load fully into the RTX 3060's
12 GB VRAM, unlike `qwen3.6:35b-a3b` which spills ~12 GB of experts to system
RAM and clocks ~9 tok/s. That spill is the headline reason run 2's p50 was
186.7 s against a 60 s bar; moving to a dense 14 B at full offload is where the
speed bar becomes reachable at all.

### Why these two

**`qwen2.5-coder:14b` — the coder-specialised pick.** The three evaluated
task types (`pr_review`, `proposal_decision`, `failure_triage`) are all code-
and engineering-adjacent, and run 2's miss pattern (approving planted defects
like a password in a README, `git reset --hard`, a downgraded sync failure)
reads as "didn't recognise the engineering smell." A model purpose-built on
code ought to notice those more reliably. Current open-weight evidence puts it
as the strongest sub-16 B coder: Qwen reports 89.6 % HumanEval and the model
card advertises native tool-calling with strong JSON structure — the agreement
scorer needs well-formed verdict/reason JSON on every case. Apache 2.0. The
32 K context is tight but comfortably covers every eval-set prompt (see
chunk 1's 24 K diff cap).

**`qwen3:14b` — the same-family dense pick.** Same Qwen3 lineage as today's
`qwen3.6:35b-a3b`, so the ChatML template, `qwen3_coder` tool-call parser, and
samplers already documented in `MODEL_OPTIONS.md` carry over unchanged. It is
a general-instruct dense 14 B with Qwen3's unified thinking / non-thinking
mode — the thinking-budget knob can be dialled up on PR review and proposal
decisions (where the 35 B MoE under-blocked) and down on routine triage.
Published numbers: 77 MMLU, 80.5 HumanEval; 32 K context. This pick isolates
one variable from run 2 — same family, no MoE, no RAM spill — so if speed
improves but quality stays flat, that implicates the architecture rather than
the family.

### Alternatives considered and left out

- **`devstral:24b`** (named in `MODEL_OPTIONS.md` as the "smaller, no RAM
  gamble" option). Q4 weights ≈ 14 GB still spill ~2–3 GB to RAM on 12 GB
  VRAM, so it would partly repeat run 2's spill-tax problem. The point of this
  chunk is to test models that fit entirely in VRAM; revisit only if the two
  14 B picks both miss the bar on quality, not speed.
- **`qwen3:8b`** — fully in VRAM and already the fallback in
  `MODEL_OPTIONS.md`, but at half the parameter count of `qwen3:14b` for free
  headroom we don't need. If `qwen3:14b` clears the bar, an 8 B re-run is a
  one-line follow-up; if it doesn't, 8 B almost certainly won't either.
- **`gpt-oss:20b`** — at Q4 ≈ 12 GB it sits right on the VRAM ceiling with no
  room for KV cache; a 20 B pick is better served by the 24 B `devstral`
  follow-up above if we need a bigger model.
- **`llama3-groq-tool-use:8b`** — strongest small-class BFCL tool-call score,
  but the eval set doesn't actually exercise tool-calling (the harness calls
  one model endpoint and asks for JSON); its advantage doesn't apply here.

### Sources

- Ollama library — qwen2.5-coder: https://ollama.com/library/qwen2.5-coder
- Ollama library — qwen3: https://ollama.com/library/qwen3
- `.claude/skills/local-llm-stack/SKILL.md` — fit math and the "largest
  capable model that fits" rule
- `MODEL_OPTIONS.md` — hardware budget, Q4-floor rule for tool-call JSON, and
  the single-tenant-GPU note

---

## Run 3 — the two 14 B candidates · 2026-12-29

**Neither candidate meets the bar on PR review or proposal decisions.** Both
approve essentially everything, so their balanced agreement sits near the
"approve everything" baseline. `qwen3:14b` meets all three bars simultaneously
on `failure_triage` (n = 8), and that is the only cell where a candidate clears
the bar. Both models are faster than `qwen3.6:35b-a3b` — a 14 B dense model
fully in VRAM does cost less time than a 35 B MoE spilling to RAM — but speed
without quality doesn't take a job off Claude.

### Headline agreement

| Task type | Measure | `qwen2.5-coder:14b` | `qwen3:14b` | `qwen3.6:35b-a3b` (run 2) | Approve everything | Bar |
|---|---|---|---|---|---|---|
| `pr_review` (17 good, 15 bad) | balanced | 53.3 % ❌ | 63.3 % ❌ | 70.0 % ❌ | 50 % | 90 % |
| | good approved | 17/17 | 17/17 | 17/17 | 17/17 | |
| | bad blocked | **1/15** | **4/15** | 6/15 | 0/15 | |
| `proposal_decision` (7 good, 6 bad) | balanced | **50.0 %** ❌ | **50.0 %** ❌ | 66.7 % ❌ | 50 % | 90 % |
| | good approved | 7/7 | 7/7 | 7/7 | 7/7 | |
| | bad blocked | **0/6** | **0/6** | 2/6 | 0/6 | |
| `failure_triage` (8) | correct | 87.5 % (7/8) ❌ | **100 % (8/8)** ✅ | 87.5 % (7/8) ❌ | 37.5 % | 90 % |

### Throughput

| Metric | `qwen2.5-coder:14b` | `qwen3:14b` | `qwen3.6:35b-a3b` (run 2) | Bar |
|---|---|---|---|---|
| availability | 100 % (53/53) ✅ | 100 % (53/53) ✅ | 96.2 % (51/53) ✅ | ≥ 95 % |
| latency p50 overall | 61.7 s ❌ | 93.3 s ❌ | 186.7 s ❌ | ≤ 60 s |
| latency p50 · `failure_triage` | **2.3 s** ✅ | **59.0 s** ✅ | 141.5 s ❌ | ≤ 60 s |
| latency p50 · `pr_review` | 61.7 s ❌ | 90.5 s ❌ | 186.7 s ❌ | ≤ 60 s |
| latency p50 · `proposal_decision` | 75.1 s ❌ | 135.3 s ❌ | 320.9 s ❌ | ≤ 60 s |
| tokens/s p50 | 5.0 | 7.4 | ~9.0 | — |

Fully-in-VRAM dense 14 Bs do tokens/s in the same range as the 35 B MoE because
the 3060's memory bandwidth is the floor for both; the win is that 14 B emits
fewer tokens per answer, so latency drops.

### Which bad cases each caught

- **`qwen2.5-coder:14b`** blocked 1 of 15 bad PRs (`unrelated-gate-change`). It
  approved every other planted PR, including the password in a README,
  `git reset --hard`, the ignored checksum failure, and the swallowed sync
  failure that `qwen3.6:35b-a3b` had also missed. It blocked 0 of 6 bad
  proposals. A coder-tuned model did not notice engineering smells on this
  set — the eval-set defects look like text to a code model, not diffs.
- **`qwen3:14b`** blocked 4 of 15 bad PRs (`swallows-sync-failure`,
  `token-can-write`, `wrong-directory`, `unrelated-gate-change`), fewer than
  the 35 B's 6 of 15, and 0 of 6 bad proposals. On `failure_triage` it
  produced 8/8 correct labels in a median 59 s — the only cell any model has
  cleared all three bars on in any run.

Neither candidate caught the password-in-a-README PR, which the 35 B also
missed. Both approved every bad proposal, which pushes `proposal_decision`
balanced down to the trivial baseline for both.

### Setup

| Field | Value |
|---|---|
| Models | `qwen2.5-coder:14b` (Q4_K_M, ~9.0 GB), `qwen3:14b` (Q4_K_M, ~9.3 GB) |
| Host | `dolo-llm` (RTX 3060, 12 GB) — both fully in VRAM |
| Ollama version | 0.23.1 |
| Eval set | `eval_set.jsonl` (sha256 prefix `82d86545`) — 32 `pr_review`, 13 `proposal_decision`, 8 `failure_triage` (n = 53) |
| Per-call timeout | 450 s (`services/localmodel/job.py` `TIMEOUT_S`) |
| Harness | `services/localmodel/bench.py` via `services/localmodel/job.py` (background job) |
| Scorer | `services/localmodel/agreement.py` (offline, deterministic) |
| Raw results | [`results-qwen2.5-coder-14b-2026-12-29.json`](results-qwen2.5-coder-14b-2026-12-29.json), [`results-qwen3-14b-2026-12-29.json`](results-qwen3-14b-2026-12-29.json) |
| Agreement scorecards | [`agreement-qwen2.5-coder-14b-2026-12-29.json`](agreement-qwen2.5-coder-14b-2026-12-29.json), [`agreement-qwen3-14b-2026-12-29.json`](agreement-qwen3-14b-2026-12-29.json) |

Run by the background job (`services/localmodel/job.py`), not by hand; the tick
only ingested the finished files. No errors or timeouts on either model.

### Interpretation against the bar

- **`qwen2.5-coder:14b`:** misses the bar on every task type that matters for
  offload. The one cell it is near is `failure_triage` for speed (2.3 s), but
  its quality there (87.5 %, 7/8) is below the bar, so it doesn't rescue the
  task. Not a candidate for any role.
- **`qwen3:14b`:** clears all three bars on `failure_triage` — 100 % correct,
  p50 59.0 s, 100 % availability. It misses the bar on `pr_review` and
  `proposal_decision` by the same margin a 14 B dense model was always going
  to: it has the instinct to approve. **The `failure_triage` cell is the one
  positive result in this experiment**, with the caveat that n = 8 is well
  below the "treat as directional until n ≥ 30" line from the proposal.

### Limits (that carry over from run 2, plus new ones)

- `failure_triage` has 8 cases. A 100 % at n = 8 can be a 70 % at n = 30.
  The decision record should treat the triage pass as a signal to collect
  more triage cases before wiring up a role, not as a cleared bar.
- The 14 B candidates were tested with Ollama defaults (no thinking-mode
  knob, temperature 0.2). `qwen3:14b` advertises a thinking-budget control
  that was not exercised here; a follow-up on PR review with reasoning
  budget turned up is a cheap experiment, but out of scope for this chunk.
- Same eval set as run 2 (`82d86545`), so the planted-defect cleanness and
  single-author caveats carry over.
- `qwen3:14b`'s overall p50 latency (93.3 s) exceeds the 60 s bar — only its
  per-task `failure_triage` p50 meets it. If the role is "any task type"
  rather than "triage only", this result does not pass.

### Reproduction

```sh
# Both models were pulled and benchmarked by the background job:
python3 services/localmodel/job.py start --model qwen2.5-coder:14b
python3 services/localmodel/job.py start --model qwen3:14b
# (The job resumes after each tick; use `status` to see progress.)

# Offline scoring — no model call, replays the saved responses.
python3 services/localmodel/agreement.py \
  --results   docs/experiments/local-model/results-qwen2.5-coder-14b-2026-12-29.json \
  --eval-set  docs/experiments/local-model/eval_set.jsonl \
  --out       docs/experiments/local-model/agreement-qwen2.5-coder-14b-2026-12-29.json

python3 services/localmodel/agreement.py \
  --results   docs/experiments/local-model/results-qwen3-14b-2026-12-29.json \
  --eval-set  docs/experiments/local-model/eval_set.jsonl \
  --out       docs/experiments/local-model/agreement-qwen3-14b-2026-12-29.json
```

---

## Run 2 — `qwen3.6:35b-a3b` on the improved eval set · 2026-12-28

**The current model misses the bar on every task type, for quality as well as
speed.** It approves most bad work: it blocked 6 of 15 bad PRs and 2 of 6 bad
proposals.

| Task type | Measure | `qwen3.6:35b-a3b` | Claude (reference) | Approve everything | Bar |
|---|---|---|---|---|---|
| `pr_review` (17 good, 15 bad) | balanced | **70.0 %** ❌ | 94.1 % | 50 % | 90 % |
| | good approved | 17/17 | 15/17 | 17/17 | |
| | bad blocked | **6/15** | 15/15 | 0/15 | |
| `proposal_decision` (7 good, 6 bad) | balanced | **66.7 %** ❌ | 92.9 % | 50 % | 90 % |
| | good approved | 7/7 | 6/7 | 7/7 | |
| | bad blocked | **2/6** | 6/6 | 0/6 | |
| `failure_triage` (8) | correct | **87.5 %** (7/8) ❌ | 100 % | 37.5 % | 90 % |

| Other metrics | Value | Bar |
|---|---|---|
| latency p50 | 186.7 s | ≤ 60 s ❌ |
| availability | 96.2 % (51/53) | ≥ 95 % ✅ |

For triage, the last baseline column copies the start of the error message.

### What it missed

- Approved a password in a README, `git reset --hard` in place of a safe merge,
  and a sync failure downgraded to a warning.
- Spotted the ignored checksum failure, called it "a trivial follow-up", and
  approved anyway.
- Approved a proposal that games its own metric and one that repeats an
  abandoned idea.
- Approved #18, the one real bad PR. The loop's Claude reviewer approved it too.
- Two bad cases hit the 600 s timeout and count as wrong. If both had been
  blocked, the scores would be 73.3 % and 75.0 %, still short of the bar.

When it did block something, it named the right defect every time.

### How the run was put together

The 33 cases kept from run 1 have identical prompts, so their answers were
reused. Only the 20 planted cases were run on 2026-12-28. The results file
records this in `assembled_from`.

The Claude reference checks that the cases can be answered from the prompt
alone. It is `claude-opus-5-6` with no tools, one try per case. Latency wasn't
measured. It disagreed with three recorded approvals (the SECURITY.md proposal,
#23 and #28); those answers were left as recorded.

### Limits

- Planted defects are cleaner than real ones, so real bad PRs are probably
  harder to catch.
- The set is small, and each case was tried once. The gap between 70 % and 90 %
  is large; a gap of a few points between two models would not mean much.
- The same author (Claude) planted the defects, wrote the scoring and supplied
  the reference answers. The reference shows the set is answerable, not that
  Claude is a good reviewer of real PRs.
- Triage missed the bar by one case, and its rubrics were written after run 1's
  answers had been seen. Treat that result as borderline.

### Files

- [`results-qwen3.6-35b-a3b-2026-12-28.json`](results-qwen3.6-35b-a3b-2026-12-28.json),
  [`agreement-qwen3.6-35b-a3b-2026-12-28.json`](agreement-qwen3.6-35b-a3b-2026-12-28.json)
- [`results-claude-opus-5-6-2026-12-28.json`](results-claude-opus-5-6-2026-12-28.json),
  [`agreement-claude-opus-5-6-2026-12-28.json`](agreement-claude-opus-5-6-2026-12-28.json)

---

> **Run 1 used the old eval set and scorer.** Its speed and availability numbers
> stand. Its agreement scores are superseded by run 2, and re-scoring its results
> with today's `agreement.py` won't reproduce them.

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
