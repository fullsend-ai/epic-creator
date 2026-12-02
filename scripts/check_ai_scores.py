#!/usr/bin/env python3
"""Check that every epic with AI signals has a computed implementability score.

compute_ai_scores.py writes ai_implementability_score and ai_implementability
from each epic's signal block (ai_signals for Implementation epics,
investigation_signals for Investigation epics). If scoring fails or never
reaches an epic, both fields stay null and the epic ships unscored. This
check catches that while the decomposition is still being reviewed and
revised, instead of after submission.

An epic with no signal block is not checked (there is nothing to score).

Usage:
    python3 scripts/check_ai_scores.py [--artifacts-dir DIR] RHAISTRAT-ID ...

Exit codes:
    0  every epic that has a signal block has a score and a class
    1  at least one epic has a signal block but a null score or class,
       or an epic file's frontmatter cannot be read
    2  usage error
"""

import argparse
import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import read_frontmatter
from compute_ai_scores import find_epic_files

SIGNAL_BLOCKS = ("ai_signals", "investigation_signals")
SCORE_FIELDS = ("ai_implementability_score", "ai_implementability")

STATUS_SCORED = "scored"
STATUS_NO_SIGNALS = "no_signals"
STATUS_NULL = "null"
STATUS_UNREADABLE = "unreadable"


def expected_block(data):
    """The signal block compute_ai_scores.py scores this epic from."""
    if data.get("type") == "Investigation":
        return "investigation_signals"
    return "ai_signals"


def check_epic(data):
    """Classify one epic's frontmatter.

    Returns (status, null_fields, problem), where status is one of:
      scored      has a signal block and both score fields are set
      no_signals  has no signal block (not checked)
      null        has a signal block but a null score or class
    null_fields lists the null score fields. problem explains why
    compute_ai_scores.py cannot score the epic when the block it needs is
    missing or not a mapping, else None.
    """
    if all(data.get(block) is None for block in SIGNAL_BLOCKS):
        return STATUS_NO_SIGNALS, [], None
    null_fields = [f for f in SCORE_FIELDS if data.get(f) is None]
    if not null_fields:
        return STATUS_SCORED, [], None
    block = expected_block(data)
    value = data.get(block)
    problem = None
    if value is None:
        problem = (f"type {data.get('type')!r} is scored from {block}, "
                   f"which is missing")
    elif not isinstance(value, dict):
        problem = (f"type {data.get('type')!r} is scored from {block}, "
                   f"which is not a mapping")
    return STATUS_NULL, null_fields, problem


def check_strategy(artifacts_dir, strat_id):
    """Check every main-plan and branch epic file of a strategy.

    Returns a list of dicts with path, epic_id, status, null_fields,
    blocks (the signal blocks present) and problem.
    """
    results = []
    for path in find_epic_files(strat_id, artifacts_dir):
        epic_id = os.path.basename(path)[:-3]
        problem = None
        try:
            data, _ = read_frontmatter(path)
        except Exception as e:
            problem = f"{type(e).__name__}: {e}"
        else:
            # read_frontmatter returns {} (without raising) when the closing
            # delimiter is missing or the YAML root is not a mapping.
            if not isinstance(data, dict) or not data:
                problem = ("no frontmatter mapping found (missing closing "
                           "--- delimiter or YAML root is not a mapping)")
        if problem:
            results.append({
                "path": path, "epic_id": epic_id,
                "status": STATUS_UNREADABLE, "null_fields": [],
                "blocks": [], "problem": problem,
            })
            continue
        status, null_fields, problem = check_epic(data)
        results.append({
            "path": path,
            "epic_id": data.get("epic_id") or epic_id,
            "status": status,
            "null_fields": null_fields,
            "blocks": [b for b in SIGNAL_BLOCKS if data.get(b) is not None],
            "problem": problem,
        })
    return results


def format_result(result, strat_id):
    """Return an actionable message for a result, or None if it passes."""
    epic_id = result["epic_id"]
    rescore = shlex.join(["python3", "scripts/compute_ai_scores.py",
                          strat_id])
    if result["status"] == STATUS_UNREADABLE:
        return (f"UNREADABLE {epic_id}: frontmatter cannot be parsed "
                f"({result['problem']}).\n"
                f"  Fix the frontmatter of {result['path']}, then run: "
                f"{rescore}")
    if result["status"] != STATUS_NULL:
        return None
    null_fields = result["null_fields"]
    verb = "is" if len(null_fields) == 1 else "are"
    lines = [f"NULL {epic_id}: has {' and '.join(result['blocks'])} but "
             f"{' and '.join(null_fields)} {verb} null - "
             f"compute_ai_scores.py did not score it."]
    if result["problem"]:
        lines.append(f"  Cause: {result['problem']}. Write the signal block "
                     f"that matches the epic type (or correct the type).")
    lines.append(f"  Fix: run {rescore} and correct any ERROR it reports "
                 f"for this epic, then re-run this check.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("strat_ids", nargs="+", metavar="RHAISTRAT-ID",
                        help="Strategy IDs whose epics to check")
    parser.add_argument("--artifacts-dir", default="artifacts",
                        help="Artifacts directory (default: artifacts)")
    args = parser.parse_args(argv)

    counts = {STATUS_SCORED: 0, STATUS_NO_SIGNALS: 0, STATUS_NULL: 0,
              STATUS_UNREADABLE: 0}
    for strat_id in args.strat_ids:
        for result in check_strategy(args.artifacts_dir, strat_id):
            counts[result["status"]] += 1
            message = format_result(result, strat_id)
            if message:
                print(message)

    print(f"AI score check: {counts[STATUS_SCORED]} scored, "
          f"{counts[STATUS_NULL]} with signals but a null score, "
          f"{counts[STATUS_UNREADABLE]} unreadable, "
          f"{counts[STATUS_NO_SIGNALS]} without signals")
    return 1 if counts[STATUS_NULL] or counts[STATUS_UNREADABLE] else 0


if __name__ == "__main__":
    sys.exit(main())
