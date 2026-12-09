#!/usr/bin/env bash
# The workspace bootstrap: prepares the checkout for an epic-decompose run.
#
# One entry point for every launcher — the fullsend pre-script, a CI job, a
# local checkout — so none of them has to know the order these steps need:
#
#   1. Repository mode (ADR-0176) loads the resolver sources the run will
#      read. fetch-architecture-context.sh links .context to that snapshot,
#      so it must exist first. No-op when the flag is off, or when a launcher
#      already loaded the sources on the host (the fullsend pre-script does,
#      because the sandbox has no GitHub access).
#   2. The architecture context. Exits early when EPIC_SKIP_BOOTSTRAP is set,
#      i.e. a launcher that already prepared it.
#   3. The RHAI component list. Skipped when EPIC_SKIP_COMPONENT_FETCH is set,
#      i.e. a launcher that pre-provisioned it.
#
# Safe to run repeatedly: every step reuses what is already there.
set -euo pipefail

cd -- "$(dirname -- "$0")/.."

# Repository mode's loader validates the resolver config with jsonschema, so
# the loader is the only step that needs requirements.txt installed; a
# flag-off checkout without it still bootstraps.
if [ -n "${EPIC_CREATOR_REPOSITORY_MODE:-}" ]; then
  repository_mode="$(python3 scripts/repository_resolution.py flag)"
  if [ "${repository_mode}" = "on" ] && \
     [ ! -f tmp/repo-resolution/sources/manifest.json ]; then
    python3 scripts/repository_resolution.py load
  fi
fi

bash scripts/fetch-architecture-context.sh
python3 scripts/fetch_components.py
