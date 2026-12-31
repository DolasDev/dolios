# Convenience targets for the dolios stack.
#
# Host stack (`up`, `down`, `logs`, `ps`) is Postgres + the containerized
# hermes-agent employees (see infra/hermes/ and docker-compose.yml).
# `llm-*` targets operate on the dolo-llm stack and are intended to be run
# *on the dolo-llm machine itself* after this repo is checked out there.
#
# The single RTX 3060 hosts one model server at a time, so `llm-up` frees the
# GPU (stops any other container reserving it) before serving — see
# infra/gpu-stack.sh.

SWITCH := ./infra/gpu-stack.sh

.PHONY: up down restart logs coder-logs ps env \
        llm-up llm-down llm-logs llm-ps gpu-status \
        usage usage-decide usage-test employee \
        coder-preflight coder-test \
        audit audit-gaps audit-test \
        backlog-next backlog-test chunks-test \
        tick tick-test prompts-test install-coder-cron ask ask-q \
        localmodel-test \
        matrix-up matrix-up-register matrix-logs matrix-down \
        coverage

up:
	docker compose up -d

down:
	docker compose down

restart: down up

logs:
	docker compose logs -f

# Follow just the autonomous-coder container.
coder-logs:
	docker compose logs -f hermes-autonomous-coder

ps:
	docker compose ps

# Free the GPU (stop other GPU containers), then bring up the Dolios LLM stack.
llm-up:
	$(SWITCH) up

llm-down:
	$(SWITCH) down

llm-logs:
	docker compose -f compose.dolo-llm.yml logs -f

llm-ps:
	docker compose -f compose.dolo-llm.yml ps

# Show running containers + VRAM usage.
gpu-status:
	$(SWITCH) status

env:
	@test -f .env || (cp .env.example .env && echo "Created .env from .env.example — edit it before \`make up\`.")

# Spare-capacity gate — the orchestrator's pre-dispatch check. See
# services/usage-gate/README.md.
usage:
	@python3 services/usage-gate/usage_gate.py

# Emit a dispatch/hold decision; exits 1 on hold so shell can branch on $?.
usage-decide:
	@python3 services/usage-gate/usage_gate.py --decide

usage-test:
	@cd services/usage-gate && python3 test_usage_gate.py

# Materialize a checked-in employee spec into a hermes-agent profile.
#   make employee ROLE=autonomous-coder
#   DRY_RUN=1 make employee ROLE=autonomous-coder
employee:
	@test -n "$(ROLE)" || (echo "usage: make employee ROLE=<role> (see employees/)"; exit 2)
	@./scripts/materialize-employee.sh $(ROLE)

# autonomous-coder dispatcher (services/coder/). Needs coder.yaml on the host.
coder-preflight:
	@python3 services/coder/dispatch.py --preflight-only

coder-test:
	@cd services/coder && rc=0; for t in test_*.py; do \
	  echo "== $$t"; python3 $$t | tail -1; \
	  python3 $$t >/dev/null 2>&1 || rc=1; \
	done; exit $$rc

# Repo health audit — the deterministic half of the discovery loop. Appends a
# snapshot to .dolios/metrics/dolios/history.jsonl. See services/auditor/ and
# docs/metrics.md.
audit:
	@python3 services/auditor/audit.py --repo . --name dolios \
	  --history .dolios/metrics/dolios/history.jsonl

# Just the ranked gaps (no full snapshot). Useful for spot-checks.
audit-gaps:
	@python3 services/auditor/audit.py --repo . --name dolios --gaps

audit-test:
	@cd services/auditor && python3 test_audit.py && python3 test_coverage_api.py \
	  && python3 test_pr_api.py

# Run the full test suite under coverage.py. Each services/<svc>/test_*.py is
# invoked from its own service dir (the tests import sibling modules by bare
# name), with COVERAGE_FILE pinned to the repo-root `.coverage` so parallel
# writes all land in one place. --source is absolute because the relative
# `source` in pyproject.toml would resolve against the service dir after the
# `cd` and match nothing. `coverage combine` merges the data; coverage json
# + xml are written at the repo root (both gitignored); `coverage report`
# prints to stdout. --fail-under=0 is deliberate: we don't ship a threshold
# until we've seen a real baseline — the follow-up proposal raises it.
coverage:
	@rm -f .coverage .coverage.* coverage.json coverage.xml
	@export COVERAGE_FILE=$(CURDIR)/.coverage; \
	 RCFILE=$(CURDIR)/pyproject.toml; \
	 rc=0; \
	 for svc in services/auditor services/usage-gate services/coder services/localmodel; do \
	   for t in $$svc/test_*.py; do \
	     [ -f "$$t" ] || continue; \
	     echo "== $$t"; \
	     (cd $$svc && python3 -m coverage run --rcfile=$$RCFILE --source=$(CURDIR)/services $$(basename $$t)) || rc=1; \
	   done; \
	 done; \
	 python3 -m coverage combine --rcfile=$$RCFILE 2>/dev/null || true; \
	 python3 -m coverage json --rcfile=$$RCFILE -o coverage.json || rc=1; \
	 python3 -m coverage xml  --rcfile=$$RCFILE -o coverage.xml || rc=1; \
	 python3 -m coverage report --rcfile=$$RCFILE --fail-under=0 || rc=$$?; \
	 exit $$rc

# Deterministic priority picker — what the supervisor cron runs each tick.
# Emits JSON: kind ∈ {audit, propose, empty, error}. See services/coder/backlog.py.
backlog-next:
	@python3 services/coder/backlog.py --next

backlog-test:
	@cd services/coder && python3 test_backlog.py

chunks-test:
	@cd services/coder && python3 test_chunks.py

# Single-tick orchestrator. What the supervisor cron runs each tick:
# preflight → backlog.py → switch on kind. Replaces the prose prompt template,
# so the 35B model never has to compose shell commands.
tick:
	@python3 services/coder/tick.py

tick-test:
	@cd services/coder && python3 test_tick.py

prompts-test:
	@cd services/coder && python3 test_prompts.py

# Local-model benchmark harness (services/localmodel/). Tests use a fake HTTP
# client; no `dolo-llm` connection required.
localmodel-test:
	@cd services/localmodel && python3 test_bench.py
	@cd services/localmodel && python3 test_job.py
	@cd docs/experiments/local-model && python3 test_build_eval_set.py
	@cd services/localmodel && python3 test_agreement.py
	@cd docs/experiments/local-model && python3 test_planted_cases.py

# Conduit (self-hosted Matrix homeserver) — see infra/matrix/README.md.
# `matrix-up-register` opens registration ONE time so you can create the bot +
# your account; then run `matrix-up` (registration closed again) to lock it.
matrix-up:
	docker compose up -d matrix

matrix-up-register:
	CONDUIT_ALLOW_REGISTRATION=true docker compose up -d matrix
	@echo
	@echo "Conduit is up with registration OPEN. Create accounts, then run:"
	@echo "  make matrix-up   # closes registration again"

matrix-logs:
	docker compose logs -f matrix

matrix-down:
	docker compose stop matrix

# Talk to the autonomous-coder. Interactive TUI session against the live
# profile — the 35B has tool access to read tick-log.jsonl, the ledger,
# recent commits, open PRs, audit history, memories, etc. Good for asking
# "what's been done lately?", "why did chunk 3 cost more?", "show me the
# latest reflect memory", etc.
ask:
	@docker compose exec --user hermes -w /opt/data/repos/dolios \
	  hermes-autonomous-coder hermes -p autonomous-coder --tui

# One-shot question. `make ask-q Q="what work has been done this week?"`
ask-q:
	@docker compose exec --user hermes -w /opt/data/repos/dolios \
	  hermes-autonomous-coder hermes -p autonomous-coder chat -q "$(Q)"

# Install the cron wrapper at the path `hermes cron --script` expects.
# hermes resolves `--script <name>` relative to the PROFILE dir, i.e.
# ~/.hermes/profiles/autonomous-coder/scripts/ (in-container:
# /opt/data/profiles/autonomous-coder/scripts/) — NOT the global
# ~/.hermes/scripts/. One-time setup per host.
install-coder-cron:
	@mkdir -p $(HOME)/.hermes/profiles/autonomous-coder/scripts
	@install -m 0755 infra/hermes/scripts/dolios-tick.sh \
	  $(HOME)/.hermes/profiles/autonomous-coder/scripts/dolios-tick.sh
	@install -m 0755 infra/hermes/scripts/dolios-watchdog.sh \
	  $(HOME)/.hermes/profiles/autonomous-coder/scripts/dolios-watchdog.sh
	@install -m 0755 infra/hermes/scripts/dolios-daily-report.sh \
	  $(HOME)/.hermes/profiles/autonomous-coder/scripts/dolios-daily-report.sh
	@install -m 0755 infra/hermes/scripts/dolios-approvals-digest.sh \
	  $(HOME)/.hermes/profiles/autonomous-coder/scripts/dolios-approvals-digest.sh
	@install -m 0755 infra/hermes/scripts/dolios-approvals.sh \
	  $(HOME)/.hermes/profiles/autonomous-coder/scripts/dolios-approvals.sh
	@echo "Installed wrapper at $(HOME)/.hermes/profiles/autonomous-coder/scripts/dolios-tick.sh"
	@echo "Installed wrapper at $(HOME)/.hermes/profiles/autonomous-coder/scripts/dolios-watchdog.sh"
	@echo "Now register the cron from inside the container:"
	@echo "  docker compose exec --user hermes hermes-autonomous-coder hermes -p autonomous-coder cron create \\"
	@echo "    '0,30 3-11 * * *' --no-agent --script dolios-tick.sh \\"
	@echo "    --name dolios-coder-loop --workdir /opt/data/repos/dolios"
	@echo "and the hourly watchdog (pages over Matrix when the loop is stuck):"
	@echo "  docker compose exec --user hermes hermes-autonomous-coder hermes -p autonomous-coder cron create \\"
	@echo "    '15 * * * *' --no-agent --script dolios-watchdog.sh \\"
	@echo "    --name dolios-coder-watchdog --workdir /opt/data/repos/dolios"
	@echo "and the daily progress report (13:00 UTC = 7am Central):"
	@echo "  docker compose exec --user hermes hermes-autonomous-coder hermes -p autonomous-coder cron create \\"
	@echo "    '0 13 * * *' --no-agent --script dolios-daily-report.sh \\"
	@echo "    --name dolios-daily-report --workdir /opt/data/repos/dolios"
	@echo "(the old dolios-approvals-digest cron is superseded; remove it)"
