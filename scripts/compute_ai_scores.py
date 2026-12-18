#!/usr/bin/env python3
"""Compute AI implementability scores from individual signal values.

Reads the epic's signal set from frontmatter and writes ai_implementability
+ ai_implementability_score back. Implementation epics use ai_signals (summed
against the thresholds below); Investigation epics use investigation_signals
(a routing model with guards — see classify_investigation).

Implementation thresholds:
    score >= 3  → High
    0 <= score <= 2 → Medium
    score <= -1 → Low

Signal values are agent-typed, so they are checked against the epic-task
schema (SCHEMAS in artifact_utils) before anything is summed: a value outside
the declared enum (e.g. ai_signals.human_process_gates: -2) is reported with
the epic, field and value, that strategy gets no scores, and the script exits
1 so the pipeline fails the strategy instead of handing it to the judges.

Usage:
    python3 scripts/compute_ai_scores.py RHAISTRAT-1234 RHAISTRAT-1235
    python3 scripts/compute_ai_scores.py --all
"""

import glob
import os
import sys

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import (SCHEMAS, _validate_field, read_frontmatter,
                            update_frontmatter)

SIGNAL_FIELDS = [
    "change_specificity",
    "pattern_precedent",
    "adapter_pattern",
    "existing_foundation",
    "open_questions",
    "external_dependency",
    "human_process_gates",
    "repo_access",
    "architecture_claims",
]

# Investigation epics use a separate, purpose-built signal set (see
# artifact_utils epic-task schema). It predicts, at decomposition time,
# whether the AI skill can resolve the unknowns or a person should.
INVESTIGATION_SIGNAL_FIELDS = [
    "question_specificity",
    "source_accessibility",
    "local_runnability",
    "cluster_hardware_dependence",
    "human_judgment_required",
]

SIGNAL_BLOCKS = ("ai_signals", "investigation_signals")


class InvalidSignalsError(ValueError):
    """An epic carries signal values the epic-task schema does not allow.

    ``errors`` lists one message per violation, each naming the epic, the
    field and the value.
    """

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def signal_errors(data):
    """Schema violations in an epic's signal blocks (empty list if valid).

    Each message names the field and the offending value, e.g.
    "ai_signals.human_process_gates: -2 not in [-1, 0, 1]".
    """
    schema = SCHEMAS["epic-task"]
    errors = []
    for block in SIGNAL_BLOCKS:
        if data.get(block) is not None:
            errors.extend(_validate_field(block, data[block], schema[block]))
    return errors


def classify(score):
    if score >= 3:
        return "High"
    elif score >= 0:
        return "Medium"
    else:
        return "Low"


def classify_investigation(signals):
    """Routing classification for Investigation epics.

    Returns (score, classification). The class is a routing decision
    (High = assign to the AI skill, Medium = hybrid: skill does the desk/
    local parts and hands off the rest, Low = assign to a person), NOT a
    pure function of the score — two guards override the sum:

      - Low guard: the skill can't meaningfully proceed — questions are too
        vague (question_specificity < 0), OR there is no AI-reachable oracle
        (nothing readable that *contains* the answer AND nothing runnable),
        OR the blockers drag the net negative.
      - High gate: only when nothing must be handed to a cluster or a human
        (both blockers == 0); any blocker caps the routing at Medium.
    """
    s = {f: (signals.get(f) or 0) for f in INVESTIGATION_SIGNAL_FIELDS}
    total = sum(s.values())
    spec = s["question_specificity"]
    src = s["source_accessibility"]
    run = s["local_runnability"]
    cluster = s["cluster_hardware_dependence"]
    human = s["human_judgment_required"]

    if spec < 0 or (src <= 0 and run <= 0) or total <= -1:
        return total, "Low"
    if total >= 2 and cluster == 0 and human == 0:
        return total, "High"
    return total, "Medium"


def compute_for_epic(epic_path):
    """Compute and write score for a single epic file.

    Returns (epic_id, score, classification) on success, or None if
    the epic has no ai_signals.

    Raises:
        InvalidSignalsError: a signal value violates the schema; nothing is
            written.
    """
    data, _ = read_frontmatter(epic_path)
    if not data:
        return None

    epic_id = data.get("epic_id", os.path.basename(epic_path))
    errors = signal_errors(data)
    if errors:
        raise InvalidSignalsError(f"{epic_id} {e}" for e in errors)

    # Dispatch on the epic type, not on which signal block happens to be
    # present — an epic carrying a stale/duplicated block must still be scored
    # by its declared type's rubric. Investigation -> routing model; everything
    # else -> Implementation signal sum.
    if data.get("type") == "Investigation":
        inv = data.get("investigation_signals")
        if not isinstance(inv, dict):
            return None
        total, classification = classify_investigation(inv)
    else:
        signals = data.get("ai_signals")
        if not signals or not isinstance(signals, dict):
            return None

        total = 0
        for field in SIGNAL_FIELDS:
            val = signals.get(field, 0)
            if val is None:
                val = 0
            total += val

        classification = classify(total)

    old_score = data.get("ai_implementability_score")
    old_class = data.get("ai_implementability")

    if old_score != total or old_class != classification:
        update_frontmatter(epic_path, {
            "ai_implementability_score": total,
            "ai_implementability": classification,
        }, "epic-task")
        changed = " (updated)"
    else:
        changed = ""

    return epic_id, total, classification, changed


def epic_files_for(strat_id):
    """Every epic file of a strategy, main-plan and conditional branch."""
    # Two explicit patterns: conditional decompositions name their epics
    # {strat_id}-BRANCH-<X>-E00N.md, which {strat_id}-E*.md cannot match — the
    # 2026-08-19 eval's case-007 shipped 7 of 8 epics unscored because of it.
    # (Not {strat_id}*-E*.md: that would cross-match longer strategy ids
    # sharing the prefix.)
    return sorted(
        glob.glob(f"artifacts/epic-tasks/{strat_id}-E*.md")
        + glob.glob(f"artifacts/epic-tasks/{strat_id}-BRANCH-*-E*.md"))


UNREADABLE_ERRORS = (yaml.YAMLError, OSError, UnicodeDecodeError, ValueError)


def scan_strategy_signals(strat_id):
    """Check every epic of a strategy against the signal schema.

    Returns (errors, unreadable). ``errors`` holds the schema violations of
    the readable epics, each message prefixed with the epic id. ``unreadable``
    lists (path, exception) for each epic whose frontmatter could not be
    read. An unreadable epic never ends the scan, so it cannot mask a
    violation in another epic of the same strategy.
    """
    errors = []
    unreadable = []
    for path in epic_files_for(strat_id):
        try:
            data, _ = read_frontmatter(path)
        except UNREADABLE_ERRORS as exc:
            unreadable.append((path, exc))
            continue
        if not data:
            continue
        epic_id = data.get("epic_id", os.path.basename(path))
        errors.extend(f"{epic_id} {e}" for e in signal_errors(data))
    return errors, unreadable


def compute_for_strategy(strat_id):
    """Compute scores for all epics of a strategy. Returns count of epics processed.

    Raises:
        InvalidSignalsError: some epic of the strategy carries a signal value
            the schema does not allow; no epic of the strategy is scored.
    """
    epic_files = epic_files_for(strat_id)

    if not epic_files:
        print(f"  {strat_id}: no epic files found", file=sys.stderr)
        return 0

    errors, unreadable = scan_strategy_signals(strat_id)
    if errors:
        raise InvalidSignalsError(errors)
    if unreadable:
        raise unreadable[0][1]

    count = 0
    for path in epic_files:
        result = compute_for_epic(path)
        if result:
            epic_id, score, classification, changed = result
            print(f"  {epic_id}: {score} ({classification}){changed}",
                  file=sys.stderr)
            count += 1
        else:
            print(f"  {os.path.basename(path)}: no signals, skipped",
                  file=sys.stderr)

    return count


def main():
    if len(sys.argv) < 2:
        print("Usage: compute_ai_scores.py [--all | STRAT-ID ...]",
              file=sys.stderr)
        sys.exit(1)

    if sys.argv[1] == "--all":
        epic_files = sorted(glob.glob("artifacts/epic-tasks/*-E*.md"))
        strat_ids = set()
        for path in epic_files:
            basename = os.path.basename(path)
            parts = basename.rsplit("-E", 1)
            if len(parts) == 2:
                strat_ids.add(parts[0])
        strat_ids = sorted(strat_ids)
    else:
        strat_ids = sys.argv[1:]

    total = 0
    invalid = []
    unreadable = []
    for strat_id in strat_ids:
        print(f"Computing scores for {strat_id}:", file=sys.stderr)
        try:
            total += compute_for_strategy(strat_id)
        except InvalidSignalsError as e:
            invalid.append(strat_id)
            for error in e.errors:
                print(f"  ERROR: {error}", file=sys.stderr)
            print(f"  {strat_id}: invalid signal values, not scored",
                  file=sys.stderr)
        except UNREADABLE_ERRORS as e:
            # One unreadable epic must not abort scoring of the strategies
            # after it.
            unreadable.append(strat_id)
            print(f"  ERROR: {strat_id}: unreadable epic frontmatter "
                  f"({type(e).__name__}: {e}); not scored", file=sys.stderr)

    print(f"Computed scores for {total} epics across "
          f"{len(strat_ids)} strategies", file=sys.stderr)
    if invalid:
        print(f"ERROR: invalid signal values in {len(invalid)} "
              f"strategies: {' '.join(invalid)}", file=sys.stderr)
    if invalid or unreadable:
        sys.exit(1)


if __name__ == "__main__":
    main()
