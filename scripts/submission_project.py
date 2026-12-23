#!/usr/bin/env python3
"""Resolve the Jira project each epic is submitted to (fullsend ADR 0181).

A workload's `submission.project` is either a plain project key, meaning one
destination for every epic it creates, or a lookup:

    submission:
      project:
        from: repository
        via: <path to the map, inside the group's pinned sources>
        default: <project for work items with no resolved repository>

The lookup fails closed. A resolved repository the map does not cover stops
the run before anything is written; `default` covers only epics that have no
resolved repository at all, and every use of it is recorded.
"""
import hashlib
import os

import yaml


class ProjectResolutionError(ValueError):
    """The submission project cannot be determined."""


def is_lookup(declared):
    """True when submission.project names a map rather than one project."""
    return isinstance(declared, dict)


def load_map(declared, snapshot_root):
    """Read the repository -> project map from the group's pinned sources.

    `snapshot_root` is the directory the resolver loaded its sources into, so
    the map is read at the commit the run pinned rather than from the working
    tree.
    """
    via = declared.get("via")
    if not via:
        raise ProjectResolutionError(
            "submission.project declares a lookup with no 'via' path")
    if os.path.isabs(via) or ".." in via.split(os.sep):
        raise ProjectResolutionError(
            f"submission.project via {via!r} must be relative and free of '..'")
    for base in _candidate_roots(snapshot_root):
        path = os.path.join(base, via)
        if os.path.exists(path):
            return _parse(path)
    raise ProjectResolutionError(
        f"submission.project map {via!r} is not in the loaded sources; "
        f"looked under {snapshot_root}")


def _candidate_roots(snapshot_root):
    """The map lives inside one of the declared sources' snapshots."""
    if not snapshot_root or not os.path.isdir(snapshot_root):
        return []
    roots = [snapshot_root]
    roots += [os.path.join(snapshot_root, d)
              for d in sorted(os.listdir(snapshot_root))
              if os.path.isdir(os.path.join(snapshot_root, d))]
    return roots


def _parse(path):
    try:
        with open(path) as f:
            raw = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        raise ProjectResolutionError(
            f"cannot read submission project map {path}: {e}") from e
    table = (raw or {}).get("repositories")
    if not isinstance(table, dict) or not table:
        raise ProjectResolutionError(
            f"submission project map {path} has no 'repositories' table")
    for key, project in table.items():
        if not isinstance(key, str) or not key:
            raise ProjectResolutionError(
                f"submission project map {path}: invalid repository key "
                f"{key!r}")
        if not isinstance(project, str) or not project.strip():
            raise ProjectResolutionError(
                f"submission project map {path}: repository {key!r} has no "
                f"project")
    return table


def resolve(declared, repository_key, table=None, epic_id=None):
    """The project one epic is created in.

    `declared` is the descriptor's submission.project. `repository_key` is the
    epic's resolved repository, or None when it has none. Returns
    (project, reason) so the caller can record why a fallback was used.
    """
    if not is_lookup(declared):
        return declared, "workload"
    if table is None:
        raise ProjectResolutionError(
            "submission.project is a lookup but no map was loaded")
    where = f"{epic_id}: " if epic_id else ""
    if not repository_key:
        default = declared.get("default")
        if not default:
            raise ProjectResolutionError(
                f"{where}no resolved repository and the workload declares no "
                f"default project")
        return default, "default (no resolved repository)"
    project = table.get(repository_key)
    if not project:
        # Fails closed: `default` is not a catch-all for a resolved
        # repository the map does not cover (ADR 0181).
        raise ProjectResolutionError(
            f"{where}resolved repository {repository_key!r} is not in the "
            f"submission project map; add it, or the run cannot place this "
            f"epic. The default project covers only epics with no resolved "
            f"repository.")
    return project, f"map ({repository_key})"


def map_fingerprint(declared, snapshot_root):
    """A digest of the map this run will route by, or None when not routing.

    Binds the map to the run the way ADR 0166 binds the descriptor and the
    policies. Without it a map that moves between planning and submission is
    used unnoticed, and a retry after an ambiguous create can search a
    project the map no longer names (fullsend ADR 0181).

    The content is digested rather than the source commit: the map may share
    a commit with unrelated files, and what matters is whether the routing
    changed.
    """
    if not is_lookup(declared):
        return None
    table = load_map(declared, snapshot_root)
    canonical = "\n".join(f"{k}={table[k]}" for k in sorted(table))
    return hashlib.sha256(canonical.encode()).hexdigest()


def destinations(plan):
    """Every distinct project a plan will write to, sorted."""
    return sorted({e["project"] for e in plan if e.get("project")})
