#!/usr/bin/env python3
"""Deterministic lookups for repository resolution (no model judgment).

Usage:
    python3 lookup.py hints   --manifest <manifest.json> --request <request.json>
    python3 lookup.py details --manifest <manifest.json> --keys <key1>,<key2>

`hints` is Phase 1: tracker components -> repository keys, from the
mapping source; mapping keys missing from the repository data are dropped
(the source loader reports them at load). It prints `{"skipped": "no-components"}` or
`{"skipped": "no-mapping"}` when Phase 1 does not apply.

`details` resolves repository keys to namespace path, name, and the canonical
URL, from the architecture context's structured repository data. A key that
cannot be resolved is a hard failure.

Canonical URL (ADR-0176): `https://<host>/<namespace path>/<name>`, all
lowercase, no `.git`, no trailing slash. The namespace path may be nested
(`group/subgroup`). A URL that cannot be normalized is a hard error.
"""

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sources import SourceError, read_manifest, source_dir  # noqa: E402

_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


class ResolutionError(Exception):
    """A deterministic lookup failed. Always a hard failure."""

    kind = "resolution"


# --- canonical URL -----------------------------------------------------------

def canonical_repo_url(host, namespace, name):
    """Build the canonical URL from its parts, or raise if a part is invalid."""
    host = (host or "").lower()
    if not _HOST.match(host):
        raise ResolutionError(f"invalid repository host: {host!r}")
    segments = (namespace or "").lower().split("/")
    name = (name or "").lower()
    if name.endswith(".git"):
        name = name[:-4]
    for segment in [*segments, name]:
        if segment in (".", "..") or not _SEGMENT.match(segment):
            raise ResolutionError(
                f"invalid repository path segment {segment!r} in "
                f"{namespace!r}/{name!r}")
    return f"https://{host}/{'/'.join(segments)}/{name}"


def _load_json(path, what):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ResolutionError(f"cannot read {what} {path}: {e}") from e


def load_component_map(manifest, root):
    """Return {repository key: entry} from the structured repository data."""
    data = manifest["repository_data"]
    path = source_dir(manifest, root, data["source"]) / data["path"]
    raw = _load_json(path, "repository data")
    components = raw.get("components") if isinstance(raw, dict) else None
    if not isinstance(components, dict) or not components:
        raise ResolutionError(f"repository data has no components: {data['path']}")
    return components


def _select_repository(entry, preferred_org):
    """The (namespace, name) a repository key publishes.

    The repository data may record a component's fork lineage — origin,
    community fork(s), product fork — as full `org/name` strings, upstream
    first. When it does, the published repository is selected from the
    lineage rather than the product-level `repo_org`/`repo_name` (which
    receives code by automated sync, not by contribution):

    - the lineage entry from the group's configured `preferred_org`, when
      the lineage has one (the community-fork level for this group);
    - otherwise the lineage origin (the first entry);
    - a component without a usable lineage keeps its own
      `repo_org`/`repo_name` (shared upstreams consumed directly have no
      fork chain).
    """
    lineage = entry.get("lineage")
    candidates = [s for s in (lineage if isinstance(lineage, list) else [])
                  if isinstance(s, str) and s.count("/") >= 1]
    if candidates:
        chosen = next((s for s in candidates
                       if preferred_org and s.split("/")[0] == preferred_org),
                      candidates[0])
        namespace, _, name = chosen.rpartition("/")
        return namespace, name
    return entry.get("repo_org"), entry.get("repo_name")


def resolve_details(manifest, root, keys, components=None):
    """Resolve repository keys to {key, namespace, name, url}. Unknown key = error."""
    components = components if components is not None else \
        load_component_map(manifest, root)
    data = manifest["repository_data"]
    host = data["host"]
    preferred_org = data.get("preferred_org") or ""
    details = []
    for key in keys:
        entry = components.get(key)
        if not isinstance(entry, dict):
            raise ResolutionError(
                f"repository key {key!r} is not in the repository data")
        namespace, name = _select_repository(entry, preferred_org)
        if not namespace or not name:
            raise ResolutionError(
                f"repository key {key!r} has no namespace path or name")
        url = canonical_repo_url(host, namespace, name)
        details.append({"key": key, "namespace": namespace.lower(),
                        "name": name.lower(), "url": url})
    return details


def _mapping_source(manifest):
    for source in manifest["sources"]:
        if source["role"] == "mapping":
            return source
    return None


def read_mapping(manifest, root):
    """Return the mapping as written, or None when no mapping source is declared.

    The mapping is {tracker component: [repository keys]}. A malformed file is
    a hard configuration failure.
    """
    source = _mapping_source(manifest)
    if source is None:
        return None
    if len(source["paths"]) != 1:
        raise ResolutionError("the mapping source must declare exactly one file")
    path = Path(root) / source["snapshot"] / source["paths"][0]
    try:
        raw = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise ResolutionError(f"cannot read mapping {source['paths'][0]}: {e}") from e

    mapping = raw.get("components") if isinstance(raw, dict) else None
    if not isinstance(mapping, dict):
        raise ResolutionError("mapping must have a 'components' table")
    for component, keys in mapping.items():
        if not isinstance(component, str) or not isinstance(keys, list) or \
                not keys or not all(isinstance(k, str) and k for k in keys):
            raise ResolutionError(
                f"mapping entry {component!r} must list one or more repository keys")
    return mapping


def split_stale_keys(mapping, known):
    """(mapping without unknown keys, sorted unknown keys).

    A component whose keys are all unknown leaves the mapping, so it is
    reported as unmapped rather than mapped to nothing.
    """
    stale = sorted({k for keys in mapping.values() for k in keys if k not in known})
    kept = {}
    for component, keys in mapping.items():
        live = [k for k in keys if k in known]
        if live:
            kept[component] = live
    return kept, stale


def load_mapping(manifest, root, components_map=None):
    """Return {tracker component: [repository keys]}, or None when no mapping.

    The mapping holds hints, and Phase 2 confirms or overrides every hint
    with evidence: a key missing from the selected repository data (it left
    the component map in a newer release) is dropped, not a failure. The
    source loader reports dropped keys once, at load (stale_mapping_keys).
    """
    mapping = read_mapping(manifest, root)
    if mapping is None:
        return None
    known = components_map if components_map is not None else \
        load_component_map(manifest, root)
    return split_stale_keys(mapping, known)[0]


def stale_mapping_keys(manifest, root):
    """Mapping keys missing from the repository data, sorted.

    Returns None without a mapping source.
    """
    mapping = read_mapping(manifest, root)
    if mapping is None:
        return None
    return split_stale_keys(mapping, load_component_map(manifest, root))[1]


def phase1_hints(manifest, root, components):
    """Phase 1: the union of mapped repository keys for the given components."""
    components = [c for c in (components or []) if isinstance(c, str) and c]
    if not components:
        return {"skipped": "no-components"}
    mapping = load_mapping(manifest, root)
    if mapping is None:
        return {"skipped": "no-mapping"}
    hints = sorted({key for c in components for key in mapping.get(c, [])})
    unmapped = sorted({c for c in components if c not in mapping})
    return {"hints": hints, "unmapped_components": unmapped}


def read_request(path):
    request = _load_json(path, "request")
    if not isinstance(request, dict) or not isinstance(request.get("description"), str):
        raise ResolutionError("request must be an object with a 'description' string")
    components = request.get("components", [])
    if not isinstance(components, list):
        raise ResolutionError("request 'components' must be a list")
    hints = request.get("hints")
    if hints is not None and not isinstance(hints, str):
        raise ResolutionError("request 'hints' must be a string")
    return request


# --- CLI ---------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_hints = sub.add_parser("hints", help="Phase 1: components -> repository keys")
    p_hints.add_argument("--manifest", required=True)
    p_hints.add_argument("--request", required=True)
    p_details = sub.add_parser("details", help="repository keys -> full details")
    p_details.add_argument("--manifest", required=True)
    p_details.add_argument("--keys", required=True)
    args = parser.parse_args(argv)

    try:
        manifest, root = read_manifest(args.manifest)
        if args.command == "hints":
            request = read_request(args.request)
            result = phase1_hints(manifest, root, request.get("components"))
        else:
            keys = [k.strip() for k in args.keys.split(",") if k.strip()]
            if not keys:
                raise ResolutionError("no repository keys given")
            result = resolve_details(manifest, root, keys)
    except (ResolutionError, SourceError) as e:
        print(f"ERROR [{e.kind}]: {e}", file=sys.stderr)
        print("This is a configuration or source failure, not an unresolved "
              "result. Stop the run and report it.", file=sys.stderr)
        # Exit 2 = configuration/source failure, the same contract verify.py
        # documents; the resolve agent is told "exit 2 → stop and report".
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
