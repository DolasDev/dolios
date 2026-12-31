"""GitHub pull-request API glue: how long the loop's PRs wait before closing.

Covers the PRs nobody but the loop and its human look after: the loop's own
(`auto/coder/*` branches in this repo) and Dependabot's. "Stuck" means a PR was
open for more than 24 h. The window is based on when a PR closed, so a PR that
is still open isn't counted here yet.

Everything is computed from GitHub rather than the loop's tick log, so merging
a change to the loop's own code doesn't reset the numbers.

Like `ci_api`, this module needs no token to import: without one, or when the
API fails, the fields are null and `_note` says why.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from ci_api import GH_API, _parse_iso

WINDOW_DAYS = 30
STUCK_AFTER_HOURS = 24
LOOP_BRANCH_PREFIX = "auto/coder/"
DEPENDABOT_LOGIN = "dependabot[bot]"

_PER_PAGE = 100
# Bounds the audit's API use. Reaching it reports nulls, not a partial count.
_MAX_PAGES = 20

_NOTE_NO_TOKEN = "PR waiting time needs GitHub API access; set GH_TOKEN to enable"
_STAGE = "/pulls?state=closed"


def not_measured(note: str = _NOTE_NO_TOKEN) -> dict:
    return {
        "closed_30d": None,
        "stuck_30d": None,
        "stuck_hours_30d": None,
        "stuck_prs_30d": None,
        "_note": note,
    }


def _fetch_page(owner: str, repo: str, *, token: str, page: int) -> list[dict]:
    """GET one page of closed PRs, most recently updated first."""
    req = urllib.request.Request(
        f"{GH_API}/repos/{owner}/{repo}/pulls"
        f"?state=closed&sort=updated&direction=desc&per_page={_PER_PAGE}&page={page}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "dolios-auditor",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (hardcoded https)
        payload = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError("expected a list of pull requests")
    return payload


def _fetch_closed_since(
    owner: str, repo: str, *, token: str, cutoff: datetime,
) -> list[dict] | None:
    """Every PR closed since `cutoff` (plus some older ones), or None if the
    page limit was reached first.

    The API can't sort by close time, but a PR is never closed after its last
    update, so the first PR last updated before `cutoff` ends the search.
    """
    prs: list[dict] = []
    for page in range(1, _MAX_PAGES + 1):
        batch = _fetch_page(owner, repo, token=token, page=page)
        prs.extend(batch)
        if len(batch) < _PER_PAGE:
            return prs
        oldest = _parse_iso(batch[-1].get("updated_at"))
        if oldest is not None and oldest < cutoff:
            return prs
    return None


def _is_tracked(pr: dict) -> bool:
    if (pr.get("user") or {}).get("login") == DEPENDABOT_LOGIN:
        return True
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    # The repo is public, so a fork can name its branch auto/coder/x too.
    # `head.repo` is null when the fork has since been deleted.
    head_repo = (head.get("repo") or {}).get("full_name")
    base_repo = (base.get("repo") or {}).get("full_name")
    return (
        str(head.get("ref") or "").startswith(LOOP_BRANCH_PREFIX)
        and head_repo is not None
        and head_repo == base_repo
    )


def _compute(prs: list[dict], now: datetime) -> dict:
    """Reduce raw PRs to the audited fields.

    - `closed_30d`: tracked PRs closed (merged or not) in the window.
    - `stuck_30d` / `stuck_prs_30d`: how many of those were open for more than
      24 h, and their numbers.
    - `stuck_hours_30d`: total hours the stuck PRs were open.
    """
    cutoff = now - timedelta(days=WINDOW_DAYS)
    # Keyed by number: a PR updated between two page fetches can appear twice.
    hours_open: dict[int, float] = {}
    for pr in prs:
        created = _parse_iso(pr.get("created_at"))
        closed = _parse_iso(pr.get("closed_at"))
        if created is None or closed is None or closed < cutoff or not _is_tracked(pr):
            continue
        hours_open[pr["number"]] = (closed - created).total_seconds() / 3600
    stuck = {n: h for n, h in hours_open.items() if h > STUCK_AFTER_HOURS}
    return {
        "closed_30d": len(hours_open),
        "stuck_30d": len(stuck),
        "stuck_hours_30d": round(sum(stuck.values()), 1),
        "stuck_prs_30d": sorted(stuck),
    }


def gh_pr_metrics(
    owner: str, repo: str, *, token: str | None, now: datetime | None = None,
) -> dict:
    """Return the measured PR fields, or the null-with-`_note` shape."""
    if not token:
        return not_measured()
    now = now or datetime.now(UTC)
    try:
        prs = _fetch_closed_since(
            owner, repo, token=token, cutoff=now - timedelta(days=WINDOW_DAYS),
        )
    except urllib.error.HTTPError as exc:  # before URLError, its parent class
        return not_measured(f"PR fetch failed at {_STAGE} (HTTP {exc.code})")
    except ValueError as exc:
        return not_measured(f"PR fetch failed at {_STAGE} (parse error: {type(exc).__name__})")
    except OSError as exc:  # includes URLError and timeouts
        return not_measured(f"PR fetch failed at {_STAGE} (network error: {type(exc).__name__})")
    if prs is None:
        return not_measured(
            f"PR fetch stopped at {_STAGE}: more than {_MAX_PAGES} pages in the window"
        )
    return _compute(prs, now)
