#!/usr/bin/env python3
"""Compute epic_count and critical_path_length from the epic files on disk.

The decomposition summary carries two numbers derived from the epic DAG. Until
now the decompose and revise agents counted them and typed them into the
summary (decompose-agent.md Step 8a, revise-agent.md Step 5); a wrong typed
value is silent, and nothing downstream rejects it. This script derives both
from the ``dependencies`` frontmatter of each epic file and writes them into
the summary, the way compute_ai_scores.py writes the AI scores. The pipeline
runs it at the same transitions as compute_ai_scores.py (after DECOMPOSE,
REVISE_DECOMP and RE_REVISE), so the review agent and every later consumer (the
HTML report, submission) read computed values.

Definitions:
    epic_count            number of epic files of the strategy, branch files
                          ({ID}-BRANCH-<X>-ENNN) included.
    critical_path_length  number of epics on the longest dependency chain among
                          main-plan epics only; branch chains are not counted.
Both conventions are stated in decompose-agent.md (Conditional decomposition).

When the values cannot be computed the summary is left unchanged, the reason is
printed, and the exit status is 1: no epic files, no summary, an unreadable
epic or summary file, an epic file with no frontmatter, a summary that cannot
be written, or a dependency cycle anywhere among the epic files (main plan or
branches; no chain length is defined). A dependency on an epic that has no file
is ignored for the count. Cycles and missing epics are decomposition defects
for the review step, which runs next.

Usage:
    python3 scripts/compute_dag_metrics.py RHAISTRAT-1234 [RHAISTRAT-1235 ...]
"""

import os
import re
import sys

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import ValidationError, read_frontmatter, update_frontmatter

EPIC_DIR = "artifacts/epic-tasks"


class MetricsError(Exception):
    """The metrics of one strategy cannot be computed; the message says why."""


def _read(path):
    """read_frontmatter, with any parse or I/O failure reported as MetricsError."""
    try:
        data, body = read_frontmatter(path)
    except (yaml.YAMLError, OSError, UnicodeDecodeError, ValueError) as exc:
        raise MetricsError(f"{path}: unreadable frontmatter ({type(exc).__name__}: {exc})") from exc
    return (data if isinstance(data, dict) else {}), body


def find_epics(strat_id, epic_dir=EPIC_DIR):
    """Map epic id -> is_branch for every epic file of ``strat_id``.

    Matches {ID}-ENNN.md and {ID}-BRANCH-<X>-ENNN.md exactly, so the
    -ai-signals.md companions, the decomposition summary, and strategies whose
    id merely shares this prefix are never counted.
    """
    # The same name rule as .fullsend/epic-creator/publish-run-report.py
    # (_count_epic_files): the two must accept identical files.
    # tests/test_run_report.py (test_epic_name_pattern_parity) keeps them
    # in sync across CI. Duplicated on purpose across the host trust
    # boundary — never import one from the other.
    pat = re.compile(
        r"^(" + re.escape(strat_id) + r"-(BRANCH-[A-Z]-)?E\d{3})\.md\Z")
    epics = {}
    if os.path.isdir(epic_dir):
        # Regular files only, matching _count_epic_files exactly
        # (is_file(follow_symlinks=False)): a symlinked entry or a
        # directory named like an epic is not an epic file on either
        # side of the boundary, so the two counts can never disagree.
        with os.scandir(epic_dir) as entries:
            entries_list = list(entries)
        for entry in entries_list:
            if entry.is_symlink() and pat.match(entry.name):
                raise MetricsError(
                    f"artifacts/epic-tasks/{entry.name} is a symlink;"
                    f" epic files must be regular files")
        names = [e.name for e in entries_list
                 if e.is_file(follow_symlinks=False)]
        for name in sorted(names):
            m = pat.match(name)
            if m:
                epics[m.group(1)] = bool(m.group(2))
    return epics


def read_dependencies(epic_ids, epic_dir=EPIC_DIR):
    """Map epic id -> list of dependency ids (strings only) from frontmatter."""
    deps = {}
    for eid in epic_ids:
        path = os.path.join(epic_dir, eid + ".md")
        data, _ = _read(path)
        if not data:
            # No fence, or YAML that is not a mapping: treating it as a node with
            # no dependencies would shorten the chain and overwrite the summary.
            raise MetricsError(f"{path}: no frontmatter")
        d = data.get("dependencies")
        deps[eid] = [x for x in d if isinstance(x, str)] if isinstance(d, list) else []
    return deps


def longest_chain(nodes, deps):
    """Number of epics on the longest dependency chain within ``nodes``.

    Only edges between members of ``nodes`` count. Returns None on a cycle.
    """
    depth = {}
    on_stack = set()

    def visit(e):
        if e in depth:
            return depth[e]
        if e in on_stack:
            raise ValueError("cycle")
        on_stack.add(e)
        best = 1
        for t in deps.get(e, []):
            if t in nodes:
                best = max(best, 1 + visit(t))
        on_stack.discard(e)
        depth[e] = best
        return best

    try:
        return max((visit(e) for e in sorted(nodes)), default=0)
    except ValueError:
        return None


def compute_metrics(strat_id, epic_dir=EPIC_DIR):
    """Return {"epic_count", "critical_path_length"}; raise MetricsError if not computable."""
    epics = find_epics(strat_id, epic_dir)
    if not epics:
        raise MetricsError("no epic files found")
    deps = read_dependencies(epics, epic_dir)
    # Cycles are checked over every epic file, branches included (as the eval's
    # dag_valid check does), before the main-plan chain is measured: a cycle
    # confined to one branch would otherwise go unseen.
    if longest_chain(set(epics), deps) is None:
        raise MetricsError("dependency cycle among the epic files")
    main = {e for e, is_branch in epics.items() if not is_branch} or set(epics)
    return {"epic_count": len(epics), "critical_path_length": longest_chain(main, deps)}


def compute_for_strategy(strat_id, epic_dir=EPIC_DIR):
    """Write the computed values into the summary.

    Returns True if the summary holds the computed values (written now or
    already correct), False if they could not be computed or written; the
    reason is printed and the summary is left unchanged.
    """
    summary = os.path.join(epic_dir, f"{strat_id}-decomposition.md")
    try:
        if not os.path.exists(summary):
            raise MetricsError("no decomposition summary")
        metrics = compute_metrics(strat_id, epic_dir)
        data, _ = _read(summary)
        old = {k: data.get(k) for k in metrics}
        if old != metrics:
            try:
                update_frontmatter(summary, dict(metrics), "decomp-summary")
            except ValidationError as exc:
                raise MetricsError(f"summary frontmatter invalid, not updated: {exc}") from exc
            except OSError as exc:
                raise MetricsError(f"summary could not be written ({type(exc).__name__}: {exc})") from exc
    except MetricsError as exc:
        print(f"  {strat_id}: NOT computed, summary left unchanged: {exc}", file=sys.stderr)
        return False
    note = "" if old == metrics else (
        f" (updated from {old['epic_count']}/{old['critical_path_length']})")
    print(f"  {strat_id}: epic_count={metrics['epic_count']} "
          f"critical_path_length={metrics['critical_path_length']}{note}", file=sys.stderr)
    return True


def main():
    if len(sys.argv) < 2:
        print("Usage: compute_dag_metrics.py STRAT-ID [STRAT-ID ...]", file=sys.stderr)
        sys.exit(2)
    ids = sys.argv[1:]
    done = sum(compute_for_strategy(s) for s in ids)
    print(f"DAG metrics computed for {done} of {len(ids)} strategies", file=sys.stderr)
    sys.exit(0 if done == len(ids) else 1)


if __name__ == "__main__":
    main()
