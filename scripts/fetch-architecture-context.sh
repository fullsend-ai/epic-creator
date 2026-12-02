#!/bin/bash
# Fetches the RHOAI architecture context via sparse checkout.
# Safe to run multiple times — pulls updates if already cloned.

# Pinned product version. Must move together with the architecture source in
# config/resolver.yaml (its paths and commit pin), so decomposition and
# repository resolution always see the same architecture view. A test
# (tests/test_repository_pipeline.py) fails when the two drift apart.
ARCHITECTURE_VERSION="rhoai-3.6"

if [ -n "${EPIC_SKIP_BOOTSTRAP:-}" ]; then
  echo "EPIC_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

CONTEXT_DIR=".context/architecture-context"

if [ -d "$CONTEXT_DIR" ]; then
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$ARCHITECTURE_VERSION"
  git -C "$CONTEXT_DIR" pull --quiet
else
  git clone --depth 1 --filter=blob:none --sparse https://github.com/opendatahub-io/architecture-context "$CONTEXT_DIR"
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$ARCHITECTURE_VERSION"
fi

echo "Architecture context ready: $CONTEXT_DIR/architecture/$ARCHITECTURE_VERSION"
