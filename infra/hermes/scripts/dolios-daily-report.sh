#!/bin/bash
# Daily Matrix progress report: what the autonomous-coder did over the last
# 24h and WHY (decider/reviewer reasoning, picker rationale, principles
# cited), what needs a human, and any change the loop made to how it steers
# itself. Replaces the old approvals digest now that proposals are decided
# autonomously (services/coder/decider.py). Installed by
# `make install-coder-cron`; register with:
#   hermes -p autonomous-coder cron create '0 13 * * *' --no-agent \
#     --script dolios-daily-report.sh --name dolios-daily-report \
#     --workdir /opt/data/repos/dolios
# (13:00 UTC = 7:00 CST / 8:00 CDT, after the last overnight tick.)
#
# HOME / REPOS_ROOT: same overrides as dolios-tick.sh (gh/git config lives
# under /opt/data, not the per-profile cron HOME).
set -e
export HOME=/opt/data
export REPOS_ROOT=/opt/data/repos
exec python3 /opt/data/repos/dolios/services/coder/report.py "$@"
