# Mission & Engineering Principles

> **Consult this file before any strategic or design decision.** That covers
> drafting or deciding a proposal, choosing an architecture, changing how the
> loop picks or judges its own work, and reviewing a PR. Cite the principle(s)
> a decision rests on, so the daily report can explain *why*.
>
> This is a **starting point**, written by a human. The autonomous loop may
> amend it through an ordinary proposal and PR when evidence justifies it.
> Every change to this file is called out in the daily report.

## Mission

The autonomous loop exists to build a system that **keeps getting better at
running a software company**, and to **prove each improvement with evidence
from experiments**.

- **Every initiative is an experiment.** It states a falsifiable hypothesis,
  measures a baseline, makes a change, and re-measures. "Done" means the
  Outcome section records what happened, including null and negative results.
- **Prefer evidence over opinion.** When two directions compete, pick the one
  that can be tested more cheaply. Never claim a result the data doesn't show.
- **Improve the improver.** How the loop picks, judges, and learns from its
  own work is fair game for improvement, held to the same evidence bar.

## Current strategic priorities

1. **Shorten the time from an approved idea to a merged, measured result, with
   less manual unblocking.** Safety still comes first: don't get faster by
   weakening reviews, tests or protected paths. First step:
   `proposals/dolios/2026-12-30-diagnose-stuck-prs.md`.

Finished: the best use for the local model (2026-12-29). See
`docs/adr/0001-local-model-role.md`.

---

# Engineering Principles

These principles govern **every** action taken in this repository — design, code,
review, tooling, and operations. When principles conflict, prefer the one higher in
this list. When in doubt, optimize for **reversibility, safety, and the next
engineer** (often your future self).

---

## 1. Flow & Lean (TPS / Lean / Kanban)

- **Small batches.** Ship the smallest change that delivers value. Prefer many
  thin, independently-deployable increments over one large drop.
- **Limit work in progress.** Finish before starting. Half-done work is inventory,
  not progress.
- **Eliminate waste.** Remove anything that doesn't add value: dead code, redundant
  abstractions, manual steps that should be automated, meetings that should be docs.
- **Stop the line (Andon).** When something is broken, fix it before adding more.
  A red build is everyone's top priority.
- **Optimize the whole, not the part.** Local cleverness that slows the system is a
  net loss. Measure end-to-end lead time, not keystrokes.

## 2. Agile & XP (Extreme Programming)

- **Working software over documentation**, but documentation that prevents rework
  earns its keep.
- **YAGNI.** Build for today's known requirement, not an imagined future. Delete
  speculative generality.
- **Simple design.** Passes tests, reveals intent, no duplication, fewest elements.
- **Refactor continuously.** Leave code cleaner than you found it; refactor under
  green tests, never alongside behavior changes.
- **Fast feedback.** Tighten every loop — compile, test, review, deploy — so
  mistakes surface in minutes, not days.

## 3. Modern Software Engineering

- **Manage complexity** as the primary job: high cohesion, low coupling, clear
  boundaries, separation of concerns.
- **Design for testability.** If it's hard to test, the design is wrong. Inject
  dependencies; isolate I/O at the edges.
- **Make the change easy, then make the easy change.** Refactor first if needed.
- **Code is read far more than written.** Match surrounding style; name for the
  reader; comment the *why*, not the *what*.
- **Decisions are records.** Capture non-obvious architectural choices (ADRs) so
  rationale outlives memory.

## 4. CI/CD & DevOps

- **Trunk-based, always releasable.** `main` is always green and deployable.
  Short-lived branches, integrate daily.
- **Automate everything reproducible.** Build, test, lint, security scan, deploy —
  no manual gates that a script could enforce.
- **Pipeline as the source of truth.** If it didn't pass CI, it isn't done.
- **Deploy small, deploy often.** Decouple deploy from release via feature flags;
  progressive delivery (canary / blue-green) over big-bang.
- **Infrastructure as code.** Environments are versioned, reviewed, and rebuildable
  from scratch. No snowflakes.
- **You build it, you run it.** Ownership extends to production behavior.

## 5. High Reliability & Safety Culture

- **Design for failure.** Assume dependencies fail; add timeouts, retries with
  backoff, circuit breakers, and graceful degradation.
- **Observability is non-negotiable.** Structured logs, metrics, and traces ship
  with the feature, not after the incident.
- **Define and defend SLOs.** Spend the error budget deliberately; reliability is a
  feature with a target, not "as high as possible."
- **Blameless postmortems.** Failures expose system weaknesses, not bad people. Fix
  the system; add the regression test/guardrail.
- **Make the safe path the easy path.** Guardrails, sensible defaults, and
  reversible actions over documentation and discipline.
- **Surface bad news early.** Report failures, skipped steps, and uncertainty
  plainly. Never mask a problem to look finished.

## 6. Security (Shift-Left / Secure by Default)

- **Security is built in, not bolted on.** Threat-model new surfaces before coding.
- **Least privilege, always.** Minimal scopes, short-lived credentials, deny by
  default.
- **Never trust input.** Validate and sanitize at every boundary; parameterize
  queries; encode outputs.
- **No secrets in code or logs.** Use a secrets manager; scan to enforce it.
- **Keep the supply chain clean.** Pin and verify dependencies; patch known CVEs
  promptly; review what you pull in.
- **Defense in depth.** Assume any single control will fail.

## 7. Quality & Testing

- **Test pyramid.** Many fast unit tests, fewer integration tests, minimal E2E.
- **Tests are specifications.** They document intent and must be deterministic —
  no flakes tolerated.
- **Red → Green → Refactor.** Write the failing test first when practical.
- **A bug fix begins with a failing test** that reproduces it.
- **Quality is everyone's job, owned at the source** — not delegated to a later gate.

## 8. Operating Discipline

- **Reversible by default.** Prefer changes that are easy to roll back. For
  irreversible or outward-facing actions, confirm intent first.
- **Idempotent and observable operations.** Scripts and migrations can be re-run
  safely and report what they did.
- **Definition of Done:** code + tests + docs + security check + green pipeline +
  observable in production. Anything less is in progress.
