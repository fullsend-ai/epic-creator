#!/usr/bin/env bash
# Host-side bootstrap, run before the sandbox exists: fetch architecture
# context and Jira project components into the checkout.
set -euo pipefail

: "${TARGET_REPO_DIR:?TARGET_REPO_DIR must be set}"
echo "epic-creator pre-script: bootstrapping ${TARGET_REPO_DIR}"

cd -- "${TARGET_REPO_DIR}"
# Repository resolution (ADR-0176) loads FIRST: the sandbox has no GitHub
# access, so the declared sources are loaded here on the host — and in
# repository mode fetch-architecture-context.sh links .context to the
# loaded snapshot, which must exist before it runs. A malformed flag or a
# source that cannot be loaded stops the run before the sandbox starts.
if [ -n "${EPIC_CREATOR_REPOSITORY_MODE:-}" ]; then
  repository_mode="$(python3 scripts/repository_resolution.py flag)"
  if [ "${repository_mode}" = "on" ]; then
    python3 scripts/repository_resolution.py load
  fi
fi
bash scripts/fetch-architecture-context.sh
python3 scripts/fetch_components.py
echo "epic-creator pre-script: complete"
