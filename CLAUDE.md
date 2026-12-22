# Dolios: instructions for every Claude Code session

@PRINCIPLES.md

Everything above is imported from `PRINCIPLES.md`, and it governs all work in
this repo: design, code, review, tooling, and operations. In particular:

- **Consult it before any strategic or design decision.** When you explain a
  decision (in a PR body, a proposal, or a Decision note), name the principles
  it rests on.
- **Definition of Done** (§8) applies to every change: code, tests, docs, a
  security check, and a green pipeline.
- **A bug fix begins with a failing test** that reproduces it (§7).
- **Surface bad news early** (§5). Report failures, skipped steps, and
  uncertainty plainly in your output and PR body.

Changing `PRINCIPLES.md` itself goes through an ordinary proposal and PR with
evidence. The daily report calls out every such change to the human owner.
