# Local-model experiment

Workspace for the proposal `proposals/dolios/2026-12-22-local-model-utilization.md`:
*find the best use for the RTX 3060 local model on `dolo-llm`, if any.*

## What lives here

| Path | What it is |
|---|---|
| `build_eval_set.py` | Rebuilds `eval_set.jsonl` from the loop's own history: PR-review decisions in `.dolios/tick-log.jsonl`, proposal `Decision (...)` notes under `proposals/dolios/`, and tick-failure triage rows via `services/coder/watchdog.failure_signature`. Re-run when the loop has accumulated new history worth including. |
| `eval_set.jsonl` | The committed eval set — one JSON object per line, ~44 entries today. Three `task_type`s: `pr_review`, `proposal_decision`, `failure_triage`. Each entry carries a `prompt` (the exact text sent to the model) and a `gold` (the historical / human answer, used for shadow-mode agreement in chunk 2). |
| `results-<model>-<date>.json` | Output of `services/localmodel/bench.py`. One file per model-run so git history is a running log of what performance we saw and when. |
| `agreement-<model>-<date>.json` | Output of `services/localmodel/agreement.py` — the per-task-type agreement scorecard for a given results file. Rebuilt offline from the results file, no model call. |
| `results.md` | Running write-up of what we learned from each shadow-mode run: agreement numbers against the proposal's bar, and a per-entry explanation of the disagreements. |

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

The harness is **sequential by design** — the RTX 3060 serves one model at
a time (see `MODEL_OPTIONS.md`) and the hermes chat agent is already
sharing that card. Parallel requests would only trade latency for
contention.

The full 44-entry run against `qwen3.6:35b-a3b` takes about 2.5–3 hours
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

The scorer joins each `results.entries[i]` to its `eval_set` gold by `id`,
parses the trailing JSON the model was asked for, and applies a per-task-
type comparison:

- **pr_review** / **proposal_decision** — extract `{"decision": ...}`;
  stem-normalise so `approved` and `approve` compare equal; compare to
  gold `decision`.
- **failure_triage** — extract `{"label": ...}`; agreement = the label
  shares at least one significant word with the gold signature (the
  `kind` alone, e.g. `sync_error`, is one acceptable keyword). This is
  looser than exact match because the triage prompt asks for free text,
  not a classification.

An unparseable answer, an empty response, or a model error all count as
*disagreement* — the proposal's bar is about end-to-end task completion.

## What the harness does and does not measure

**Harness (chunk 1):** latency, tokens/s, errors, availability — the
four metrics pinned in the proposal's `metrics:` list.

**Scorer (chunk 2):** agreement with Claude's historical decisions,
offline against the committed eval set. The harness already captures
the full model responses, so the scorer never needs to re-run inference.

## Caveats baked into the eval set

- **28 PR reviews, all `approve`.** The autonomous-coder has not rejected
  or requested-changes on any PR it opened, so the review eval has no
  negative examples. "Agreement" on this task is at most an
  approve-rate check until the loop surfaces harder cases.
- **8 proposal decisions.** One abandoned, seven approved. Most were made by
  a human, two by the autonomous decider.
- **A trivial model scores 43/44.** See `trivial_baseline` in the scorecard:
  approving everything and echoing the triage prompt is enough. Agreement
  only counts to the extent that it beats that.
- **8 failure-triage rows.** Deduplicated by `watchdog.failure_signature`
  so distinct failure modes are represented exactly once. The "gold" is
  the watchdog's stable kind label (e.g. `sync_error`, `hold`,
  `audit`) — chunk 2 can score the model's free-text label against it.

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
