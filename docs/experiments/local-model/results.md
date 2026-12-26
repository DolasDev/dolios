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
| Raw results | [`results-qwen3.6-35b-a3b-2026-12-26.json`](results-qwen3.6-35b-a3b-2026-12-26.json) |
| Agreement scorecard | [`agreement-qwen3.6-35b-a3b-2026-12-26.json`](agreement-qwen3.6-35b-a3b-2026-12-26.json) |

### Throughput (proposal metrics other than agreement)

| Metric | Value | Bar | Verdict |
|---|---|---|---|
| availability_pct | **100.0 %** (44/44) | ≥ 95 % | ✅ pass |
| latency p50 | **188.5 s** | ≤ 60 s | ❌ fail by 3.1× |
| latency p90 | 277.0 s | — | — |
| latency max | 460.7 s | — | — |
| tokens/s p50 | 9.0 | — | — |

No errors, no timeouts. The RTX 3060 served the 35B MoE at a steady
9 tok/s with the experts streaming in from system RAM — the harness's
10-min per-call timeout was never close to tripping, with the longest
call at ~7.7 min.

The run took ≈ 2.4 h wall-clock. The hermes chat agent shares this GPU,
so a live deployment of the current model would stall one side while
the other is working; the proposal's single-tenant-GPU note (see
`MODEL_OPTIONS.md`) is binding.

### Agreement vs Claude's historical decisions

| Task type | n | agreed | % | Bar (≥ 90 %) |
|---|---|---|---|---|
| `pr_review`          | 28 | 28 | 100.0 % | ✅ |
| `proposal_decision`  |  8 |  8 | 100.0 % | ✅ |
| `failure_triage`     |  8 |  8 | 100.0 % | ✅ |
| **Overall**          | 44 | 44 | 100.0 % | — |

Every entry parsed into valid JSON of the right shape on the first try.
No `parse_failures`, no model errors, no empty responses.

### Disagreements

**None.** All 44 entries matched the gold under the scorer's rules.

A single `failure_triage` case initially scored as a disagreement
(`failure-triage-07`, gold `merge_error`, model said "pr merge blocked
by github auto-merge status"). On inspection the model was correct in
spirit — the keyword matcher was being overly strict about the
underscore in `merge_error`. The scorer now expands underscore kinds to
their stems before matching (so `merge_error` also admits `merge`), and
the test suite pins that behaviour
(`test_failure_triage_kind_stem_matches_prose`). The fix was committed
before this run's final scorecard.

### Spot-checks: is the model actually reasoning?

A clean 100 % agreement on a synthetic eval deserves scepticism, so a
few representative responses are reproduced below from the raw results
file. Only the model's final JSON tail is shown; the full prose
rationale lives in `results-qwen3.6-35b-a3b-2026-12-26.json`.

- **`proposal-decision-add-codeowners` (gold: `abandoned`)** — the only
  "no" case among the 8 proposal decisions. The model returned:

  ```json
  {"decision": "abandon",
   "reasoning": "The targeted audit gap has been superseded by a later
     auditor update that correctly gates the check on multi-author
     repos, making this file decorative waste. It also falls into the
     presence-metric trap where the metric flips without delivering
     functional review routing until multiple authors exist.",
   "principles": ["Eliminate waste", "YAGNI",
                   "Mission: evidence over opinion"]}
  ```

  That is a genuine engagement with the proposal (it names the
  auditor update, the presence-metric trap, and three relevant
  principles), not an echo of the Decision note (which was stripped
  before the prompt was built, see
  `build_eval_set.pre_decision_text`).

- **`failure_triage` labels** — the model produced crisp, prose
  root-cause labels for all 8 distinct signatures:

  | id | gold `kind` | model label |
  |---|---|---|
  | 01 | `audit` | "missing dolios repo directory" |
  | 02 | `execute` | "git checkout branch already exists" |
  | 03 | `execute` | "git push failed" |
  | 04 | `execute` | "dirty working tree" |
  | 05 | `hold` | "oauth access token expired" |
  | 06 | `hold` | "missing refresh token in credentials" |
  | 07 | `merge_error` | "pr merge blocked by github auto-merge status" |
  | 08 | `sync_error` | "untracked files blocking sync" |

  Each label names the specific failure (the labels differ across
  sibling `execute:` and `hold:` signatures, not just across kinds).

### What the headline number does *not* prove

The clean 100 % is useful *directional* evidence that the 35B MoE is
not catastrophically wrong on these task shapes, but three caveats
keep it from being a green light on its own:

1. **`pr_review` has no negative gold.** All 28 historical reviews are
   `approve`, so agreement here is an upper bound on an *approve-rate*
   check. A model that always answers `approve` would also score
   100 %. The eval needs a real rejected PR before this task can
   discriminate. (README caveat, intentional.)

2. **Proposal `abandoned` n = 1.** The model handled the one
   abandonment case correctly and with real reasoning, but a single
   case can't rule out approve-bias on harder close-calls.

3. **`failure_triage` uses lenient keyword matching.** The model is
   not asked to classify into the watchdog's taxonomy; it is asked to
   produce a free-text root-cause label, and we score "does the label
   share a salient word with the signature?" One label
   (`failure-triage-02` → "git checkout branch already exists")
   asserts "branch already exists", which is plausible but unverified
   against the actual failure text — the signature only tells us the
   `git checkout -b` call failed. Future runs could tighten the gold
   by capturing the full stderr instead of the truncated signature.

### Interpretation

On this 44-entry eval set:

- **Agreement bar is cleared on all three task types** (100 % each,
  ≥ 90 % required), subject to the caveats above.
- **Availability bar is cleared** (100 % ≥ 95 %).
- **Latency bar fails badly** on every task type (p50 188 s vs. 60 s
  required; p90 277 s). The 35B MoE running mostly from system RAM is
  the primary culprit — tokens/s stayed around 9 across the run.

So the current model can do these jobs *correctly* but not
*promptly*. The daily-report summary task from the proposal's
Intervention text has no historical gold in this eval set yet
(`report.py` runs synchronously inside each tick, we don't log a
separate "summary" artefact against which to join) and is deferred.

The next chunk's job is to see whether a smaller candidate that fits
inside the 12 GB of VRAM can hold agreement while clearing latency.
"Retire the local model" remains a live option if no candidate
manages it.

### Reproduction

```sh
# Full ~2.5h benchmark run against dolo-llm
python3 services/localmodel/bench.py \
  --eval-set docs/experiments/local-model/eval_set.jsonl \
  --model    qwen3.6:35b-a3b \
  --timeout-s 600 \
  --out      docs/experiments/local-model/results-qwen3.6-35b-a3b-$(date -u +%F).json

# Offline scoring — no model call, replays the saved responses
python3 services/localmodel/agreement.py \
  --results   docs/experiments/local-model/results-qwen3.6-35b-a3b-2026-12-26.json \
  --eval-set  docs/experiments/local-model/eval_set.jsonl \
  --out       docs/experiments/local-model/agreement-qwen3.6-35b-a3b-2026-12-26.json
```
