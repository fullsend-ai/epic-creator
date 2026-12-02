#!/bin/bash
# Fetches the RHOAI architecture context via sparse checkout.
# Safe to run multiple times — pulls updates if already cloned.

if [ -n "${EPIC_SKIP_BOOTSTRAP:-}" ]; then
  echo "EPIC_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

CONTEXT_DIR=".context/architecture-context"

if [ "${EPIC_CREATOR_REPOSITORY_MODE:-}" = "true" ]; then
  # Repository mode: use the version the resolver's declared paths pin, so
  # decomposition and repository resolution see the same architecture view.
  # One source of truth: config/resolver.yaml, parsed as YAML (not scraped
  # with a regex). It is only read here with the flag on — a broken file
  # never fails a flag-off run.
  ARCHITECTURE_VERSION=$(python3 -c "
import sys, yaml
config = yaml.safe_load(open('config/resolver.yaml'))
source = next((s for s in config['sources'] if s['id'] == 'architecture'), None)
if source is None:
    sys.exit('config/resolver.yaml declares no architecture source')
for path in source.get('paths', []):
    parts = path.split('/')
    if len(parts) >= 2 and parts[1].startswith('rhoai-'):
        print(parts[1].rstrip('/'))
        sys.exit(0)
sys.exit('architecture source declares no rhoai-* version path')") || exit 1
  if [ -z "$ARCHITECTURE_VERSION" ]; then
    echo "Could not determine architecture version from config/resolver.yaml"
    exit 1
  fi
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
