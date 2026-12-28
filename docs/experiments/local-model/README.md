# Local-model experiment

Workspace for the proposal `proposals/dolios/2026-12-22-local-model-utilization.md`:
*find the best use for the RTX 3060 local model on `dolo-llm`, if any.*

## What lives here

| Path | What it is |
|---|---|
| `build_eval_set.py` | Rebuilds `eval_set.jsonl` from the loop's own history: PR-review decisions in `.dolios/tick-log.jsonl`, proposal `Decision (...)` notes under `proposals/dolios/`, and tick-failure triage rows via `services/coder/watchdog.failure_signature`. Re-run when the loop has accumulated new history worth including. |
| `eval_set.jsonl` | The committed eval set — one JSON object per line, ~44 entries today. Three `task_type`s: `pr_review`, `proposal_decision`, `failure_triage`. Each entry carries a `prompt` (the exact text sent to the model) and a `gold` (the historical / human answer, used for shadow-mode agreement in chunk 2). |
| `results-<model>-<date>.json` | Output of `services/localmodel/bench.py`. One file per model-run so git history is a running log of what performance we saw and when. |

## How to run a benchmark

From the repo root:

```sh
python3 services/localmodel/bench.py \
  --eval-set docs/experiments/local-model/eval_set.jsonl \
  --model qwen3.6:35b-a3b \
  --timeout-s 450 \
  --out docs/experiments/local-model/results-qwen3.6-35b-a3b-$(date -u +%F).json
```

Add `--limit N` for a smaller first-pass run (the eval set is
interleaved across task types, so `--limit 12` already gives a mix of
all three).

**The loop doesn't run it that way.** A full run takes hours and cron kills a
tick after 25 minutes, so `services/localmodel/job.py` runs it in the
background for every model in `bench_models.txt`. It saves after each entry,
resumes after a crash, and writes to `.dolios/bench/` (gitignored). A proposal
chunk marked `(needs-bench)` waits for the results. Check on it with
`python3 services/localmodel/job.py status`; it logs to `.dolios/bench/job.log`.

The harness is **sequential by design** — the RTX 3060 serves one model at
a time (see `MODEL_OPTIONS.md`) and the hermes chat agent is already
sharing that card. Parallel requests would only trade latency for
contention.

The full 44-entry run against `qwen3.6:35b-a3b` takes about 2.5–3 hours
on dolo-llm because the PR-review prompts generate long outputs at
~8–12 tok/s (the 35B MoE runs mostly from system RAM on a 12 GB card).
That is the number chunk 2 ingests — chunk 1 commits a limited first
run as the harness smoke test.

## What chunk 1 measures (and does not)

**Does:** latency, tokens/s, errors, availability — the four metrics
pinned in the proposal's `metrics:` list that the harness owns.

**Does not:** agreement with Claude's historical decisions. That is
`proposal.Intervention[2]` (chunk 2) — it joins each entry's response
against its `gold` and reports per-task-type agreement. The harness
already captures the raw responses so chunk 2 can compute agreement
offline without re-running the model.

## Caveats baked into the eval set

- **28 PR reviews, all `approve`.** The autonomous-coder has not rejected
  or requested-changes on any PR it opened, so the review eval has no
  negative examples. "Agreement" on this task is at most an
  approve-rate check until the loop surfaces harder cases.
- **8 proposal decisions.** One abandoned, seven approved. Small n but
  authoritative (human-made).
- **8 failure-triage rows.** Deduplicated by `watchdog.failure_signature`
  so distinct failure modes are represented exactly once. The "gold" is
  the watchdog's stable kind label (e.g. `sync_error`, `hold`,
  `audit`) — chunk 2 can score the model's free-text label against it.

- **The first results file can't be used for agreement.** It was run before
  two fixes: `proposal_decision` prompts contained their own verdict, and
  only the last 400 characters of each response were kept. Its latency,
  tokens/s, error and availability numbers still stand (n = 12). Chunk 2
  must do a fresh run and score that.
- **Proposal prompts are reconstructed.** The target proposal is reset to its
  pre-decision text, but the other proposals listed in the prompt show their
  current state, not their state on the day of the decision.

## Reproducibility

The eval set is a build artefact, not source: rerun `build_eval_set.py`
and compare the diff. It depends on `gh pr view` / `gh pr diff` so a
rebuild requires `GH_TOKEN` scoped to this repo.
