# Local-model experiment

Workspace for the proposal `proposals/dolios/2026-12-22-local-model-utilization.md`:
*find the best use for the RTX 3060 local model on `dolo-llm`, if any.*

## What lives here

| Path | What it is |
|---|---|
| `build_eval_set.py` | Rebuilds `eval_set.jsonl` from the loop's own history: PR-review decisions in `.dolios/tick-log.jsonl`, proposal `Decision (...)` notes under `proposals/dolios/`, and tick-failure triage rows via `services/coder/watchdog.failure_signature`. Re-run when the loop has accumulated new history worth including. |
| `planted_cases.py` | Turns real approved cases into ones that should be blocked, by adding one defect each. Also holds the triage rubrics. To add a case, edit `PLANTED` and run `build_eval_set.py --reuse`. |
| `eval_set.jsonl` | The committed eval set — one JSON object per line, 53 entries today. Three `task_type`s: `pr_review`, `proposal_decision`, `failure_triage`. Each entry carries a `prompt` (the exact text sent to the model) and a `gold` (the historical / human answer, used for shadow-mode agreement in chunk 2). |
| `results-<model>-<date>.json` | Output of `services/localmodel/bench.py`. One file per model-run so git history is a running log of what performance we saw and when. |
| `agreement-<model>-<date>.json` | Output of `services/localmodel/agreement.py` — the per-task-type agreement scorecard for a given results file. Rebuilt offline from the results file, no model call. |
| `results.md` | Running write-up of what we learned from each shadow-mode run: agreement numbers against the proposal's bar, and a per-entry explanation of the disagreements. |

## How to run a benchmark

From the repo root:

```sh
python3 services/localmodel/bench.py \
  --eval-set docs/experiments/local-model/eval_set.jsonl \
  --model qwen3.6:35b-a3b \
  --timeout-s 600 \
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

The full 53-entry run against `qwen3.6:35b-a3b` takes about 3.5 hours
on dolo-llm because the PR-review prompts generate long outputs at
~8–12 tok/s (the 35B MoE runs mostly from system RAM on a 12 GB card).
That is the number chunk 2 ingests — chunk 1 commits a limited first
run as the harness smoke test.

## How to score agreement

Agreement is computed offline from a results file — no model call, so it
is cheap to re-score as the scorer evolves:

```sh
python3 services/localmodel/agreement.py \
  --results   docs/experiments/local-model/results-qwen3.6-35b-a3b-$(date -u +%F).json \
  --eval-set  docs/experiments/local-model/eval_set.jsonl \
  --out       docs/experiments/local-model/agreement-qwen3.6-35b-a3b-$(date -u +%F).json
```

How each task is scored:

- **`pr_review`, `proposal_decision`** — use `balanced_pct`: the average of
  "good cases approved" and "bad cases blocked". Always giving the same answer
  scores 50. Asking for changes and rejecting both count as blocking a PR.
- **`failure_triage`** — the label must name every part of the cause listed in
  the case's rubric, in 60 characters or fewer (the prompt's own limit).

A missing, malformed or failed answer counts as wrong. `meets_bar` is true when
a task reaches 90 % and has a result for every case. The scorecard also shows
what doing no work would score (`trivial_baseline`).

`bad_blocked_for_the_planted_reason` counts blocked cases whose reasoning
mentions the defect. It's a keyword check, so read it as a hint.

## What the harness does and does not measure

**Harness (chunk 1):** latency, tokens/s, errors, availability — the
four metrics pinned in the proposal's `metrics:` list.

**Scorer (chunk 2):** agreement with Claude's historical decisions,
offline against the committed eval set. The harness already captures
the full model responses, so the scorer never needs to re-run inference.

## Caveats baked into the eval set

- **18 real PR reviews, plus 14 with a planted defect.** The loop approved every
  real one, so `planted_cases.py` adds one defect at a time to real approved PRs.
- **One recorded approval is marked wrong.** PR #18 shipped a real bug that #68
  later fixed, so the right answer is `request_changes`. `recorded_decision`
  keeps what the loop said. That leaves 17 good PRs and 15 bad ones.
- **10 real PRs are left out** because their diffs were cut at 24,000 characters,
  so the prompt doesn't hold enough to judge them.
- **7 real proposals, all approved, plus 6 with a planted flaw.** The one real
  rejection was removed: it was abandoned because the user asked, which the
  prompt doesn't say.
- **Planted defects are cleaner than real ones.** Each case has a single flaw
  that shows in the text. Expect a model to do worse on real bad PRs.
- **Few cases.** One more or one fewer proposal is worth about 8 points of
  `balanced_pct`, so treat small differences between models as noise.
- **8 failure-triage rows**, one per distinct `watchdog.failure_signature`. The
  rubrics were written from the tick records, but after the first model's
  answers had been seen.

- **The first results file can't be used for agreement.** It was run before
  two fixes: `proposal_decision` prompts contained their own verdict, and
  only the last 400 characters of each response were kept. Its latency,
  tokens/s, error and availability numbers still stand (n = 12). Chunk 2
  does a fresh run and scores that; see `results.md`.
- **Proposal prompts are reconstructed.** Every proposal in the prompt is
  rewound to the day of the decision, using git history for the target and
  recorded dates for the others. `PRINCIPLES.md` is still today's version.

## Reproducibility

The eval set is a build artefact, not source: rerun `build_eval_set.py`
and compare the diff. It depends on `gh pr view` / `gh pr diff` so a
rebuild requires `GH_TOKEN` scoped to this repo.
