#!/bin/bash
# Fetches the RHOAI architecture context via sparse checkout.
# Safe to run multiple times — pulls updates if already cloned.

# Every step here is required: a failed clone, sparse-checkout, pull or
# symlink must fail the script, not be masked by the final echo. Callers
# (scripts/bootstrap.sh) rely on the exit status to stop before fetching
# components for a context that is not usable.
set -euo pipefail

if [ -n "${EPIC_SKIP_BOOTSTRAP:-}" ]; then
  echo "EPIC_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

CONTEXT_DIR=".context/architecture-context"

if [ "${EPIC_CREATOR_REPOSITORY_MODE:-}" = "true" ]; then
  # Repository mode: decomposition reads the resolver's already-loaded
  # snapshot instead of a second clone, so both see the same content at
  # the same commit — there is no window for main to move between them.
  # The pre-script loads the sources on the host before the sandbox
  # starts; a missing snapshot here means repository mode was run without
  # its loader, which is a hard error, not a reason to fall back.
  MANIFEST="tmp/repo-resolution/sources/manifest.json"
  if [ ! -f "$MANIFEST" ]; then
    echo "Repository mode is on but the resolver sources are not loaded"
    echo "($MANIFEST missing). Run the fullsend pre-script (or"
    echo "scripts/repository_resolution.py load) before bootstrap."
    exit 1
  fi
  # Version and snapshot directory both come from the manifest — the
  # source's id names its snapshot directory, so nothing is hardcoded
  # here that the loader did not already decide. A group without
  # release directories (ADR 0184: the skill's frontmatter may omit
  # the release block) has no version to detect; the snapshot is
  # linked whole and the group skill's body tells the decomposer
  # what to read.
  ARCHITECTURE_VERSION=$(python3 -c "
import json, sys
manifest = json.load(open('$MANIFEST'))
source = next((s for s in manifest['sources'] if s['role'] == 'architecture'), None)
if source is None:
    sys.exit('manifest declares no architecture source')
release = source.get('release') or {}
if release.get('selected'):
    print(release['selected'])
") || exit 1
  SNAPSHOT_DIR="tmp/repo-resolution/sources/$(python3 -c "
import json, sys
manifest = json.load(open('$MANIFEST'))
source = next((s for s in manifest['sources'] if s['role'] == 'architecture'), None)
if source is None:
    sys.exit('manifest declares no architecture source')
print(source['snapshot'])")" || exit 1
  if [ -z "$ARCHITECTURE_VERSION" ] || [ -z "$SNAPSHOT_DIR" ] || \
      [ ! -d "$SNAPSHOT_DIR" ]; then
    echo "Could not determine architecture snapshot from $MANIFEST"
    echo "(version '$ARCHITECTURE_VERSION', directory '$SNAPSHOT_DIR')"
    exit 1
  fi
  # The snapshot holds the declared paths as plain files (including
  # overlays/, which a legacy clone never provided). Link, not copy: the
  # snapshot is immutable for the run and the tree can be large.
  if [ -e "$CONTEXT_DIR" ] || [ -L "$CONTEXT_DIR" ]; then
    rm -rf "$CONTEXT_DIR"
  fi
  mkdir -p .context
  ln -s "../$SNAPSHOT_DIR" "$CONTEXT_DIR"
  if [ -n "$ARCHITECTURE_VERSION" ]; then
    echo "Architecture context ready (resolver snapshot at commit recorded in $MANIFEST):"
    echo "  $CONTEXT_DIR/architecture/$ARCHITECTURE_VERSION"
  else
    echo "Architecture context ready (resolver snapshot at commit recorded in $MANIFEST):"
    echo "  $CONTEXT_DIR (no release directories — the group skill describes the layout)"
  fi
  exit 0
fi

# Legacy path (flag off or unset — repository mode exited above):
# detect the newest rhoai-* folder, unchanged from main.
LATEST=$(curl -sL https://api.github.com/repos/opendatahub-io/architecture-context/contents/architecture | python3 -c "
import json, re, sys
entries = json.load(sys.stdin)
pattern = re.compile(r'rhoai-([0-9]+(?:\.[0-9]+)*)(?:-([A-Za-z0-9._-]+))?$')
def key(name):
    match = pattern.fullmatch(name)
    numbers = tuple(int(part) for part in match.group(1).split('.'))
    suffix = match.group(2)
    if suffix is None:
        # A bare rhoai-X.Y directory (a GA corpus) outranks its own
        # suffixed (-ea.N) early-access siblings at the same version.
        return (numbers, 1, ())
    suffix_key = tuple((1, int(part)) if part.isdigit() else (0, part)
                       for part in re.split(r'([0-9]+)', suffix) if part)
    return (numbers, 0, suffix_key)
names = [entry['name'] for entry in entries
         if isinstance(entry, dict) and isinstance(entry.get('name'), str)
         and entry.get('type', 'dir') == 'dir'
         and pattern.fullmatch(entry['name'])]
print(max(names, key=key) if names else '')
")

if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
  echo "Could not detect latest architecture version"
  exit 1
fi

ARCHITECTURE_VERSION="$LATEST"

# A symlink left by a previous repository-mode run is not a git checkout:
# remove it so this path clones fresh instead of failing its git commands
# on the snapshot and reporting success anyway.
if [ -L "$CONTEXT_DIR" ]; then
  rm "$CONTEXT_DIR"
fi

if [ -d "$CONTEXT_DIR" ]; then
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$ARCHITECTURE_VERSION"
  git -C "$CONTEXT_DIR" pull --quiet
else
  git clone --depth 1 --filter=blob:none --sparse https://github.com/opendatahub-io/architecture-context "$CONTEXT_DIR"
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$ARCHITECTURE_VERSION"
fi

echo "Architecture context ready: $CONTEXT_DIR/architecture/$ARCHITECTURE_VERSION"
