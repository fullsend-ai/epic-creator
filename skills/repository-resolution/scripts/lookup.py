#!/usr/bin/env python3
"""Deterministic lookups for repository resolution (no model judgment).

Usage:
    python3 lookup.py hints --manifest <manifest.json> --request <request.json>

`hints` is Phase 1: tracker components -> repository coordinates, from
the mapping source; mapping entries missing from the declared universe
are dropped (the source loader reports them at load). It prints
`{"skipped": "no-components"}` or `{"skipped": "no-mapping"}` when
Phase 1 does not apply.

Repository coordinates (ADR 0184) are the complete repository identity:
`server/org/name`. There are no repository keys and no expansion step —
any downstream consumer derives what it needs (a canonical URL is
`https://<server>/<org>/<name>`). A coordinate that cannot be parsed is
a hard failure.
"""

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sources import SourceError, read_manifest  # noqa: E402

_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


class ResolutionError(Exception):
    """A deterministic lookup failed. Always a hard failure."""

    kind = "resolution"


# --- repository coordinates ---------------------------------------------------

def parse_repo(value):
    """Parse `server/org/name` into (server, org, name), or raise.

    The org segment may be nested (`group/subgroup`). Everything is
    lowercased; a `.git` suffix on the name is dropped.
    """
    if not isinstance(value, str):
        raise ResolutionError(f"repository coordinate must be a string: {value!r}")
    parts = value.strip().lower().split("/")
    if len(parts) < 3:
        raise ResolutionError(
            f"repository coordinate {value!r} must be server/org/name")
    server, name = parts[0], parts[-1]
    org = "/".join(parts[1:-1])
    if name.endswith(".git"):
        name = name[:-4]
    if not _HOST.match(server):
        raise ResolutionError(f"invalid repository server: {server!r}")
    for segment in [*org.split("/"), name]:
        if segment in (".", "..") or not _SEGMENT.match(segment):
            raise ResolutionError(
                f"invalid repository path segment {segment!r} in {value!r}")
    return server, org, name


def repo_str(server, org, name):
    """The canonical coordinate string for (server, org, name)."""
    server, org, name = parse_repo(f"{server}/{org}/{name}")
    return f"{server}/{org}/{name}"


def repo_url(server, org, name):
    """The canonical URL for a repository coordinate (ADR-0176 shape).

    Generic derivation from complete coordinates — the resolver never
    builds URLs itself; publication and reporting do.
    """
    server, org, name = parse_repo(f"{server}/{org}/{name}")
    return f"https://{server}/{org}/{name}"


def _load_json(path, what):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ResolutionError(f"cannot read {what} {path}: {e}") from e


# --- universe -----------------------------------------------------------------

def _universe_source(manifest):
    for source in manifest["sources"]:
        if source["role"] == "inventory":
            return source
    return None


def load_universe(manifest, root):
    """The group's declared repositories, as a set of coordinate strings.

    Returns None when the group declares no universe — the repo-real
    check is then simply not applied; nothing about it is required.
    """
    source = _universe_source(manifest)
    if source is None:
        return None
    if len(source["paths"]) != 1:
        raise ResolutionError("the universe source must declare exactly one file")
    path = Path(root) / source["snapshot"] / source["paths"][0]
    try:
        raw = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise ResolutionError(f"cannot read universe {source['paths'][0]}: {e}") from e
    repos = raw.get("repositories") if isinstance(raw, dict) else None
    if not isinstance(repos, list) or not repos or \
            not all(isinstance(r, str) and r for r in repos):
        raise ResolutionError(
            "universe must have a 'repositories' list of coordinates")
    universe = set()
    for r in repos:
        server, org, name = parse_repo(r)
        universe.add(repo_str(server, org, name))
    return universe


# --- mapping (Phase 1 hints) ---------------------------------------------------

def _mapping_source(manifest):
    for source in manifest["sources"]:
        if source["role"] == "mapping":
            return source
    return None


def read_mapping(manifest, root):
    """Return the mapping as written, or None when no mapping source is declared.

    The mapping is {tracker component: [repository coordinates]}. A
    malformed file is a hard configuration failure.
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
    for component, repos in mapping.items():
        if not isinstance(component, str) or not isinstance(repos, list) or \
                not repos or not all(isinstance(r, str) and r for r in repos):
            raise ResolutionError(
                f"mapping entry {component!r} must list one or more repository coordinates")
    return mapping


def split_stale(mapping, universe):
    """(mapping without unknown repositories, sorted unknown coordinates).

    A component whose repositories are all unknown leaves the mapping,
    so it is reported as unmapped rather than mapped to nothing.
    `universe` may be None (group declares none) — nothing is stale then.
    """
    if universe is None:
        return mapping, []
    stale = sorted({repo_str(*parse_repo(r))
                    for repos in mapping.values() for r in repos
                    if repo_str(*parse_repo(r)) not in universe})
    kept = {}
    for component, repos in mapping.items():
        live = [r for r in repos
                if repo_str(*parse_repo(r)) in universe]
        if live:
            kept[component] = live
    return kept, stale


def load_mapping(manifest, root, universe=None):
    """Return {tracker component: [repository coordinates]}, or None when no mapping.

    The mapping holds hints, and Phase 2 confirms or overrides every hint
    with evidence: a repository missing from the declared universe (it
    left the group in a newer release) is dropped, not a failure. The
    source loader reports dropped entries once, at load
    (stale_mapping_repos).
    """
    mapping = read_mapping(manifest, root)
    if mapping is None:
        return None
    universe = load_universe(manifest, root) if universe is None else universe
    return split_stale(mapping, universe)[0]


def stale_mapping_repos(manifest, root):
    """Mapping repositories missing from the declared universe, sorted.

    Returns None without a mapping source.
    """
    mapping = read_mapping(manifest, root)
    if mapping is None:
        return None
    return split_stale(mapping, load_universe(manifest, root))[1]


def phase1_hints(manifest, root, components):
    """Phase 1: the union of mapped repository coordinates for the components."""
    components = [c for c in (components or []) if isinstance(c, str) and c]
    if not components:
        return {"skipped": "no-components"}
    mapping = load_mapping(manifest, root)
    if mapping is None:
        return {"skipped": "no-mapping"}
    hints = sorted({repo_str(*parse_repo(r))
                    for c in components for r in mapping.get(c, [])})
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
    p_hints = sub.add_parser("hints", help="Phase 1: components -> repository coordinates")
    p_hints.add_argument("--manifest", required=True)
    p_hints.add_argument("--request", required=True)
    args = parser.parse_args(argv)

    try:
        manifest, root = read_manifest(args.manifest)
        if args.command == "hints":
            request = read_request(args.request)
            result = phase1_hints(manifest, root, request.get("components"))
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
