# Employee: autonomous-coder

**Role:** spends *spare* Anthropic capacity on backlog engineering across
the Dolios apps, working toward the Mission in
[`PRINCIPLES.md`](../../PRINCIPLES.md). Deterministic code (`tick.py`)
orchestrates. Claude Code does the engineering, reviews PRs, and decides
proposals. The local model is the Matrix chat agent; whether it earns a
bigger role is an open experiment
(`proposals/dolios/2026-12-22-local-model-utilization.md`). Work lands as
PRs, never direct pushes to `main`.

- **Identity:** [`SOUL.md`](SOUL.md)
- **Model:** local `qwen3.6:35b-a3b` on dolo-llm (chat agent). No fallback,
  by design ($0 marginal API spend; see `config.yaml`).
- **Capacity gate:** [`services/usage-gate/`](../../services/usage-gate/) — run
  before every dispatch.

## Materialize

```sh
make employee ROLE=autonomous-coder
```

Writes `SOUL.md` + `config.yaml` into `~/.hermes/profiles/autonomous-coder/` and
seeds `.env` from `env.example` (fill in secrets). Re-runnable; never touches
sessions/memory/state.

## Status

Profile spec is ready. **Not yet autonomous** — `approvals.mode: manual` and the
supervisor `cron` loop is commented out until Phase 3 guardrails (branch+PR,
repo allowlist, token budget) and usage-gate token-refresh are done. See
[`ROADMAP.md`](../../ROADMAP.md) Phase 3.
