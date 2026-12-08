# Security Policy

## Supported versions

This repository tracks `main` only. The latest commit on `main` is the sole
supported version; there are no backported release branches.

| Version | Supported |
|---|---|
| `main` (latest commit) | Yes |
| Any prior commit or tag | No |

## Reporting a vulnerability

Please report suspected vulnerabilities privately, in preference order:

1. **GitHub Private Vulnerability Reporting (preferred).** Open a private
   advisory at
   <https://github.com/DolasDev/dolios/security/advisories/new>. This keeps
   the report confidential between you and the maintainers until a
   coordinated disclosure.
2. **Email.** <dolasllc@gmail.com>. Use this if GitHub's private reporting
   is unavailable or if you prefer email. PGP is not currently offered.

Please do **not** open a public GitHub issue for a suspected vulnerability.

Include, where possible: a description of the issue, the commit SHA or
version you tested against, reproduction steps or a proof of concept, and
any suggested remediation.

## Response SLA

We aim to acknowledge reports within **7 days** and provide a remediation
plan within **30 days**; absent maintainer-reporter agreement to extend,
we target coordinated public disclosure within **90 days** of the initial
report, per industry norm.

## Scope

In scope: code in this repository, including the MCP servers under
`services/`.

Out of scope: third-party services the fleet integrates with (for example
Pegasus, Anthropic, OpenRouter). Please report vulnerabilities in those
services to their respective providers.

## Safe harbor

We will not pursue legal action against researchers who make a good-faith
effort to comply with this policy.
