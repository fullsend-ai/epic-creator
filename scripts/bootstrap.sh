#!/usr/bin/env bash
# The workspace bootstrap: prepares the checkout for an epic-decompose run.
#
# One entry point for every launcher — the fullsend pre-script, a CI job, a
# local checkout — so none of them has to know the order these steps need:
#
#   1. Repository mode (ADR-0176) ensures the resolver sources the run will
#      read. fetch-architecture-context.sh links .context to that snapshot,
#      so it must exist first. ensure-loaded reuses a snapshot only when it
#      is still valid for the current configuration and reloads it otherwise,
#      on the host, where the sources are reachable.
#   2. The architecture context. Exits early when EPIC_SKIP_BOOTSTRAP is set,
#      i.e. a launcher that already prepared it.
#   3. The RHAI component list. Skipped when EPIC_SKIP_COMPONENT_FETCH is set,
#      i.e. a launcher that pre-provisioned it.
#
# EPIC_CREATOR_GROUP selects which configuration group's resolver config step
# 1 reads (config/<group>/resolver.yaml). Unset means the default
# config/resolver.yaml, which is every run today.
#
# Safe to run repeatedly: every step reuses what is already valid.
set -euo pipefail

cd -- "$(dirname -- "$0")/.."

# Validate the flag here, before importing the resolver: its module needs
# PyYAML, and an explicitly disabled mode must not depend on that. Same
# accepted values as repository_mode(): true/false, with unset or empty
# meaning off. Anything else is a hard error, as in the resolver.
case "${EPIC_CREATOR_REPOSITORY_MODE:-}" in
  ""|false)
    ;;
  true)
    # A launcher that already prepared the sources (the fullsend pre-script,
    # whose sandbox has no network) owns this step: skip it rather than
    # re-validating or reloading into an offline fetch.
    if [ -z "${EPIC_SKIP_BOOTSTRAP:-}" ]; then
      # The configuration group is named on the host, the same way the
      # repository-mode flag is: this runs before the sandbox exists, so
      # before any workload is bound and before a descriptor could name it.
      # Unset means the default single-group configuration.
      if [ -n "${EPIC_CREATOR_GROUP:-}" ]; then
        python3 scripts/repository_resolution.py ensure-loaded \
          --group "${EPIC_CREATOR_GROUP}"
      else
        python3 scripts/repository_resolution.py ensure-loaded
      fi
    fi
    ;;
  *)
    echo "ERROR: EPIC_CREATOR_REPOSITORY_MODE must be 'true' or 'false'" >&2
    exit 2
    ;;
esac

bash scripts/fetch-architecture-context.sh
python3 scripts/fetch_components.py
