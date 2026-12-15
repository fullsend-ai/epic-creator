"""Phase-aware progress checker for the epic-decompose pipeline.

Reports completion status for a list of strategy IDs based on the phase,
for humans. The pipeline itself imports ``check_id`` (with the phase-entry
freshness anchor); this CLI does not apply it, so output is only meaningful
for current phases.
"""

import argparse
import os
import sys


sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import read_frontmatter
from repository_paths import marker_path


PHASE_CHECKS = {
    "fetch": lambda id: f"artifacts/strat-tasks/{id}.md",
    "resolve_repositories": lambda id: marker_path(id),
    "decompose": lambda id: f"artifacts/epic-tasks/{id}-decomposition.md",
    "review_decomp": lambda id: f"artifacts/epic-reviews/{id}-decomp-review.md",
    "revise_decomp": lambda id: f"artifacts/epic-tasks/{id}-decomposition.md",
}



def _decompose_complete(strat_id, data):
    """Whether the decompose agent has finished writing for this strategy.

    The agent sets ``decompose_complete`` as its final action (Step 8c), so
    that field is authoritative.  When the field is absent (agent died or
    older prompt), returns False — the pipeline treats the strategy as not
    finished rather than silently proceeding with incomplete output.
    """
    return bool(data.get("decompose_complete"))


def check_id(phase, strat_id, since=None):
    """Check one ID. Returns 'completed', 'pending', or 'error'.

    ``since`` is the phase-entry freshness anchor (#85): a nanosecond
    int (state["phase_entry_ns"]). When set, an artifact last modified
    before it belongs to a previous cycle and counts as pending, so
    revise/re-review cycles can never advance on files the current
    cycle's agents did not write (rfe-creator's AISDLC-33 lesson,
    ported for the blocking-dispatch protocol). Only next-action passes
    it; the CLI never does.
    """
    result = _check_id(phase, strat_id)
    if result != "pending" and since is not None:
        path = PHASE_CHECKS[phase](strat_id)
        try:
            # Nanosecond floor: a whole-second anchor would admit a
            # same-second artifact written just before the stamp.
            stale = os.stat(path).st_mtime_ns < int(since)
        except (OSError, ValueError, TypeError):
            # Fail closed: a malformed anchor or an unreadable mtime means
            # freshness cannot be shown, so the artifact is not accepted.
            return "pending"
        if stale:
            return "pending"
    return result


def _check_id(phase, strat_id):
    """Check one ID. Returns 'completed', 'pending', or 'error'."""
    path = PHASE_CHECKS[phase](strat_id)
    if not os.path.exists(path):
        return "pending"
    if phase == "decompose":
        try:
            data, _ = read_frontmatter(path)
        except Exception:
            return "pending"
        if not data:
            return "pending"
        epic_count = data.get("epic_count")
        if not epic_count:
            return "pending"
        # Wait until the agent is done writing, not just until the summary
        # exists.  The summary is written first (Step 8a) and epic files
        # follow (Step 8b), then Step 8c edits them; advancing early hands
        # REVIEW_DECOMP a partially written decomposition.
        if not _decompose_complete(strat_id, data):
            return "pending"
        return "completed"
    if phase == "review_decomp":
        # The review agent writes the body first and sets frontmatter via
        # frontmatter.py seconds later. A file that exists without parseable
        # frontmatter is mid-write, not failed — same reasoning as the
        # decompose branch above. Returning "error" here released the
        # since-removed wait-for-wave barrier early (ERRORS=1, pending=0 ->
        # NEXT_POLL=0) in
        # three cases of the 2026-08-19 eval run, letting the dispatcher
        # advance phases while the reviewer was still writing.
        try:
            data, _ = read_frontmatter(path)
        except Exception:
            return "pending"
        if not data:
            return "pending"
        if data.get("score") is None:
            return "pending"
        if data.get("error"):
            return "error"
    if phase == "revise_decomp":
        # Same body-then-frontmatter write pattern as the review agent.
        try:
            data, _ = read_frontmatter(path)
        except Exception:
            return "pending"
        if not data:
            return "pending"
        # revised can be true (changes made) or false (no changes needed).
        # Either value means the agent finished. Only absent/None = pending.
        if data.get("revised") is not None:
            return "completed"
        return "pending"
    return "completed"


def _check_phase(phase, ids, fast, since=None):
    """Check one phase and return (completed, errors, pending, total, next_poll)."""
    completed = 0
    errors = 0
    pending_ids = []

    for strat_id in ids:
        result = check_id(phase, strat_id, since=since)
        if result == "completed":
            completed += 1
        elif result == "error":
            errors += 1
        else:
            pending_ids.append(strat_id)

    total = len(ids)
    pending = len(pending_ids)

    if pending == 0:
        next_poll = 0
    elif fast:
        next_poll = 15
    elif completed / total >= 0.75:
        next_poll = 15
    elif completed / total >= 0.5:
        next_poll = 30
    else:
        next_poll = 60

    return completed, errors, pending, total, next_poll


def _format_status(phase, completed, errors, pending, total, next_poll):
    """Format a status line for one phase."""
    parts = [f"COMPLETED={completed}/{total}"]
    if pending:
        parts.append(f"PENDING={pending}")
    if errors:
        parts.append(f"ERRORS={errors}")
    parts.append(f"NEXT_POLL={next_poll}")
    return f"{phase}: {', '.join(parts)}"


def main():
    parser = argparse.ArgumentParser(
        description="Check decomposition pipeline progress by phase")
    parser.add_argument("--phase", required=True,
                        choices=list(PHASE_CHECKS.keys()),
                        help="Pipeline phase to check")
    parser.add_argument("--id-file",
                        help="File containing IDs (one per line or "
                             "space-separated)")
    parser.add_argument("ids", nargs="*", metavar="ID",
                        help="Strategy IDs to check")
    args = parser.parse_args()

    ids = args.ids
    if args.id_file:
        with open(args.id_file) as f:
            ids = f.read().split()
    if not ids:
        print("No IDs provided", file=sys.stderr)
        sys.exit(2)

    completed, errors, pending, total, next_poll = \
        _check_phase(args.phase, ids, False)
    parts = [f"COMPLETED={completed}/{total}"]
    if pending:
        parts.append(f"PENDING={pending}")
    if errors:
        parts.append(f"ERRORS={errors}")
    parts.append(f"NEXT_POLL={next_poll}")
    print(", ".join(parts))


if __name__ == "__main__":
    main()
