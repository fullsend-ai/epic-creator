#!/bin/bash
# Fetches the RHOAI architecture context via sparse checkout.
# Safe to run multiple times — pulls updates if already cloned.

if [ -n "${EPIC_SKIP_BOOTSTRAP:-}" ]; then
  echo "EPIC_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

CONTEXT_DIR=".context/architecture-context"

if [ "${EPIC_CREATOR_REPOSITORY_MODE:-}" = "true" ]; then
  # Repository mode: pin to the version the resolver's declared paths use,
  # so decomposition and repository resolution see the same architecture
  # view. Must move together with the architecture source declared in
  # config/resolver.yaml; a test (tests/test_repository_pipeline.py) fails
  # when the two drift apart.
  ARCHITECTURE_VERSION="rhoai-3.6"
else
  # Legacy behavior, unchanged: detect the newest rhoai-* folder.
  LATEST=$(curl -sL https://api.github.com/repos/opendatahub-io/architecture-context/contents/architecture | python3 -c "import sys,json; entries=json.load(sys.stdin); names=sorted(e['name'] for e in entries if e['name'].startswith('rhoai-')); print(names[-1] if names else '')")

  if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
    echo "Could not detect latest architecture version"
    exit 1
  fi

  ARCHITECTURE_VERSION="$LATEST"
fi

if [ -d "$CONTEXT_DIR" ]; then
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$ARCHITECTURE_VERSION"
  git -C "$CONTEXT_DIR" pull --quiet
else
  git clone --depth 1 --filter=blob:none --sparse https://github.com/opendatahub-io/architecture-context "$CONTEXT_DIR"
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$ARCHITECTURE_VERSION"
fi

echo "Architecture context ready: $CONTEXT_DIR/architecture/$ARCHITECTURE_VERSION"
