#!/usr/bin/env python3
"""Compute epic_count and critical_path_length from the epic files on disk.

The decomposition summary carries two numbers derived from the epic DAG. Until
now the decompose and revise agents counted them and typed them into the
summary (decompose-agent.md Step 8a, revise-agent.md Step 3), and nothing
checked them; an off-by-one in the hand count is a common, silent error. This
script derives both from the ``dependencies`` frontmatter of each epic file and
writes them into the summary, the way compute_ai_scores.py writes the AI scores.
The pipeline runs it at the same transitions as compute_ai_scores.py (after
DECOMPOSE, REVISE_DECOMP and RE_REVISE), so the review agent and every later
consumer (the HTML report, submission) read computed values.

Definitions:
    critical_path_length  number of epics on the longest dependency chain of the
                          main plan. Branch epics ({ID}-BRANCH-<X>-ENNN) are
                          excluded, as decompose-agent.md specifies.
    epic_count            number of epic files of the strategy, main plan and
                          branches. decompose-agent.md allows either convention;
                          this one also satisfies revise-agent.md Step 4 ("matches
                          the actual number of epic files").

A dependency on an epic that has no file is ignored here (it is the reviewer's
finding, not a count). A dependency cycle leaves the summary unchanged: no
chain length is defined, and the cycle is the reviewer's finding too.

Usage:
    python3 scripts/compute_dag_metrics.py RHAISTRAT-1234 [RHAISTRAT-1235 ...]
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import ValidationError, read_frontmatter, update_frontmatter

EPIC_DIR = "artifacts/epic-tasks"


def find_epics(strat_id, epic_dir=EPIC_DIR):
    """Map epic id -> is_branch for every epic file of ``strat_id``.

    Matches {ID}-ENNN.md and {ID}-BRANCH-<X>-ENNN.md exactly, so the
    -ai-signals.md companions, the decomposition summary, and strategies whose
    id merely shares this prefix are never counted.
    """
    pat = re.compile(r"^(" + re.escape(strat_id) + r"-(BRANCH-[A-Z]-)?E\d{3})\.md$")
    epics = {}
    if os.path.isdir(epic_dir):
        for name in sorted(os.listdir(epic_dir)):
            m = pat.match(name)
            if m:
                epics[m.group(1)] = bool(m.group(2))
    return epics


def read_dependencies(epic_ids, epic_dir=EPIC_DIR):
    """Map epic id -> list of dependency ids (strings only) from frontmatter."""
    deps = {}
    for eid in epic_ids:
        data, _ = read_frontmatter(os.path.join(epic_dir, eid + ".md"))
        d = data.get("dependencies") if data else None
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
    """Return {"epic_count", "critical_path_length"} or None if not computable."""
    epics = find_epics(strat_id, epic_dir)
    if not epics:
        return None
    deps = read_dependencies(epics, epic_dir)
    main = {e for e, is_branch in epics.items() if not is_branch} or set(epics)
    cpl = longest_chain(main, deps)
    if cpl is None:
        return None
    return {"epic_count": len(epics), "critical_path_length": cpl}


def compute_for_strategy(strat_id, epic_dir=EPIC_DIR):
    """Write the computed values into the summary. Returns True if written or already correct."""
    summary = os.path.join(epic_dir, f"{strat_id}-decomposition.md")
    if not os.path.exists(summary):
        print(f"  {strat_id}: no decomposition summary, skipped", file=sys.stderr)
        return False
    if not find_epics(strat_id, epic_dir):
        print(f"  {strat_id}: no epic files found, skipped", file=sys.stderr)
        return False
    metrics = compute_metrics(strat_id, epic_dir)
    if metrics is None:
        print(f"  {strat_id}: dependency cycle among main-plan epics, summary left unchanged",
              file=sys.stderr)
        return False
    data, _ = read_frontmatter(summary)
    old = {k: (data or {}).get(k) for k in metrics}
    if old == metrics:
        print(f"  {strat_id}: epic_count={metrics['epic_count']} "
              f"critical_path_length={metrics['critical_path_length']}", file=sys.stderr)
        return True
    try:
        update_frontmatter(summary, dict(metrics), "decomp-summary")
    except ValidationError as exc:
        print(f"  {strat_id}: summary frontmatter invalid, not updated: {exc}", file=sys.stderr)
        return False
    print(f"  {strat_id}: epic_count={metrics['epic_count']} "
          f"critical_path_length={metrics['critical_path_length']} "
          f"(updated from {old['epic_count']}/{old['critical_path_length']})", file=sys.stderr)
    return True


def main():
    if len(sys.argv) < 2:
        print("Usage: compute_dag_metrics.py STRAT-ID [STRAT-ID ...]", file=sys.stderr)
        sys.exit(1)
    done = sum(compute_for_strategy(s) for s in sys.argv[1:])
    print(f"DAG metrics computed for {done} of {len(sys.argv) - 1} strategies", file=sys.stderr)


if __name__ == "__main__":
    main()
