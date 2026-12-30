# Dolios hermes-agent runtime.
#
# A thin layer over Nous Research's *official* published image (s6-overlay
# supervision, non-root with HERMES_UID remap, ENTRYPOINT /init + main-wrapper).
# We add only the host tools the `autonomous-coder` dispatcher shells out to
# and which the base image does NOT ship:
#   - gh      — opens pull requests (services/coder/dispatch.py)
#   - claude  — Claude Code, the headless engineer the supervisor dispatches to
#   - matrix  — hermes-agent's optional `[matrix]` extra (mautrix SDK + olm for
#               E2EE). Activated by setting MATRIX_HOMESERVER / MATRIX_ACCESS_TOKEN
#               in the profile .env; with those unset the adapter is dormant.
# The base already provides node/npm, git, ripgrep, openssh-client and docker-cli.
#
# Pinned by digest for reproducibility (tag `main`/`latest` as of 2026-05-27).
# To bump: pull the new digest from docker.io/nousresearch/hermes-agent. For
# Claude Code see README.md; its version and hashes live in claude-code/.
FROM docker.io/nousresearch/hermes-agent@sha256:fac5c1306df378959e15e70c171f94cf2643908a284012883d3d170f59f5682e

# Base image's final stage runs as root so s6's stage2 hook can remap UID/GID
# and chown the data volume; each supervised service then drops to the hermes
# user. We install as root and inherit that.
USER root

COPY claude-code/package.json claude-code/package-lock.json /opt/claude-code/

RUN set -eux; \
    # --- GitHub CLI (official apt repo, keyring-verified) ---
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
      -o /etc/apt/keyrings/githubcli-archive-keyring.gpg; \
    chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list; \
    apt-get update; \
    # Runtime: gh (PR opener), libolm3 (E2EE runtime for the matrix adapter).
    # Build-time only (purged at the bottom of this layer): build-essential +
    # cmake so python-olm's sdist can compile its vendored libolm into the
    # wheel. Keeping these out of the runtime image saves ~400MB.
    apt-get install -y --no-install-recommends \
      gh libolm3 \
      build-essential cmake; \
    rm -rf /var/lib/apt/lists/*; \
    # --- Claude Code (base ships node/npm). `npm ci` checks every package
    # against the hashes in package-lock.json; `npm install -g` can't. ---
    npm ci --prefix /opt/claude-code --no-audit --no-fund; \
    ln -s /opt/claude-code/node_modules/.bin/claude /usr/local/bin/claude; \
    npm cache clean --force; \
    # --- hermes-agent matrix extra (mautrix SDK + e2ee). The base image runs
    # hermes from a uv-managed venv at /opt/hermes/.venv (editable install, no
    # `pip` on PATH), so install the extras' direct deps into that venv via uv.
    # Versions track upstream pyproject.toml [project.optional-dependencies].matrix
    # — bump in lockstep with the base image digest.
    /usr/local/bin/uv pip install --python /opt/hermes/.venv/bin/python --no-cache \
      'mautrix[encryption]==0.21.0' \
      'Markdown==3.10.2' \
      'aiosqlite==0.22.1' \
      'asyncpg==0.31.0' \
      'aiohttp-socks==0.11.0'; \
    # --- drop the C toolchain now that python-olm is built ---
    apt-get purge -y --auto-remove build-essential cmake; \
    rm -rf /var/lib/apt/lists/*; \
    # --- fail loudly if any tool isn't on PATH ---
    gh --version; \
    claude --version; \
    /opt/hermes/.venv/bin/python3 -c 'import mautrix, olm'  # E2EE-capable matrix client present

# Container init hook (s6 cont-init.d) that wires git's credential helper to
# GH_TOKEN, so autonomous pushes work without SSH keys. Runs at every container
# start, after the base image's stage2 (which remaps the hermes UID/GID).
COPY --chmod=0755 cont-init.d/03-gh-git-setup /etc/cont-init.d/03-gh-git-setup

# ENTRYPOINT, CMD, HERMES_HOME=/opt/data and PATH are all inherited unchanged.
