#!/usr/bin/env python3
"""Close and unlink auto-created children for a strategy, enabling re-decomposition.

For each strategy ID provided, this script:
  1. Finds auto-created child issues in the destination project
  2. Closes each as Obsolete
  3. Removes the parent link (so the strategy's child list is clean)
  4. Removes the processed label from the strategy

Descriptor-driven (ADR 0166 / qodo #15): the destination project, the
submission issue type, the auto-created label, the processed label, and
the accepted strategy-key pattern all come from the selected workload
(--workload or the bound run's state), falling back to
today's hard-coded values when no workload is selected — the legacy
operator flow is unchanged.

Usage:
    python scripts/cleanup_epics.py [--dry-run] [--workload <id>] [--artifacts-dir DIR] STRATEGY-ID ...

Environment variables:
    JIRA_SERVER  Jira server URL (e.g. https://mysite.atlassian.net)
    JIRA_USER    Jira username/email
    JIRA_TOKEN   Jira API token
"""

import argparse
import re
import sys
import os
import urllib.parse

sys.stdout.reconfigure(line_buffering=True)

sys.path.insert(0, os.path.dirname(__file__))
from jira_utils import (
    require_env,
    api_call_with_retry,
    get_transitions,
    do_transition,
    remove_labels,
)
from submit import _journal_append, _now_iso

# Legacy fallbacks (pre-ADR single-workload values)
LEGACY_PROJECT = "RHAI"
LEGACY_ISSUE_TYPE = "Epic"
LEGACY_CREATED_LABEL = "epic-creator-auto-created"
LEGACY_PROCESSED_LABEL = "epic-creator-auto-decomposed"
LEGACY_ID_PATTERN = r"RHAISTRAT-\d+"
OBSOLETE_RESOLUTION = "Obsolete"


def _resolve_target(workload):
    """Where children live and which names this cleanup accepts.

    With a workload: its descriptor decides (qodo #15 — the cleanup tool
    must reach what the submitter creates, or a custom workload cannot
    be undone). Without one: the legacy defaults, byte for byte what
    this script always did.
    """
    if not workload:
        return {"project": LEGACY_PROJECT,
                "issue_type": LEGACY_ISSUE_TYPE,
                "created_label": LEGACY_CREATED_LABEL,
                "processed_label": LEGACY_PROCESSED_LABEL,
                "id_pattern": LEGACY_ID_PATTERN}
    src = workload.get("source") or {}
    sub = workload.get("submission") or {}
    labels = sub.get("labels") or {}
    return {"project": sub.get("project", LEGACY_PROJECT),
            "issue_type": sub.get("issue_type", LEGACY_ISSUE_TYPE),
            "created_label": labels.get("created", LEGACY_CREATED_LABEL),
            "processed_label": src.get("processed_label",
                                       LEGACY_PROCESSED_LABEL),
            "id_pattern": src.get("id_pattern", LEGACY_ID_PATTERN)}


def _jql_quote(value):
    """Escape a value for a JQL double-quoted string literal (AISDLC-991
    WI-11): descriptor fields are schema-minimal strings, so project,
    issue type, and label values get quoted rather than assumed to be
    bare JQL words — a value with a space or quote must not change the
    query's shape."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _find_auto_children(server, user, token, strat_id, target):
    """Find a strategy's auto-created children in its destination."""
    # strat_id is validated against the workload's id_pattern (or the
    # legacy RHAISTRAT pattern) before this runs; the descriptor-sourced
    # values are quoted (WI-11).
    jql = urllib.parse.quote(
        f"parent = {strat_id} "
        f"AND project = \"{_jql_quote(target['project'])}\" "
        f"AND issuetype = \"{_jql_quote(target['issue_type'])}\" "
        f"AND labels = \"{_jql_quote(target['created_label'])}\""
    )
    result = api_call_with_retry(
        server,
        f"/search/jql?jql={jql}&fields=summary,status&maxResults=100",
        user, token,
    )
    return result.get("issues", [])


def _close_as_obsolete(server, user, token, issue_key):
    """Transition an issue to Closed with Obsolete resolution.

    Returns True on success, False if already closed or transition unavailable.
    """
    transitions = get_transitions(server, user, token, issue_key)
    close_transition = None
    for t in transitions:
        if t["to"].get("name", "").lower() == "closed":
            close_transition = t
            break
    if not close_transition:
        return False
    do_transition(
        server, user, token, issue_key, close_transition["id"],
        fields={"resolution": {"name": OBSOLETE_RESOLUTION}},
    )
    return True


def _clear_parent(server, user, token, issue_key):
    """Remove the parent link from an issue."""
    body = {"fields": {"parent": None}}
    api_call_with_retry(
        server, f"/issue/{issue_key}", user, token,
        body=body, method="PUT",
    )


def cleanup_strategy(server, user, token, strat_id, target,
                     dry_run=False, artifacts_dir="artifacts"):
    """Clean up a strategy's auto-created children.

    Returns (cleaned_count, error_count).
    """
    epics = _find_auto_children(server, user, token, strat_id, target)
    if not epics:
        print(f"  No auto-created {target['issue_type']} issues found "
              f"in {target['project']}")
        return 0, 0

    print(f"  Found {len(epics)} auto-created "
          f"{target['issue_type']}(s)")
    cleaned = 0
    errors = 0

    for epic in epics:
        key = epic["key"]
        summary = epic["fields"]["summary"]
        status = epic["fields"]["status"]["name"]

        if dry_run:
            print(f"  [DRY RUN] Would close and unlink: "
                  f"{key} ({status}) — {summary[:50]}")
            cleaned += 1
            continue

        try:
            closed = True
            if status.lower() != "closed":
                if _close_as_obsolete(server, user, token, key):
                    print(f"  Closed {key} as Obsolete")
                else:
                    print(f"  ERROR: Could not close {key} "
                          f"(status: {status})", file=sys.stderr)
                    closed = False

            if not closed:
                errors += 1
                continue

            # Revoke the journal's knowledge of this create (AISDLC-991
            # WI-06): without a revoke record, a later submit's recovery
            # would adopt this closed epic — or reconcile would re-find
            # it by summary — instead of creating fresh on
            # re-decomposition. Recorded after the close succeeds but
            # BEFORE the unlink (qodo review): if the append fails, the
            # parent link stays and a cleanup retry can rediscover the
            # issue; --dry-run never reaches here. The journal follows
            # the submission's --artifacts-dir so a custom tree's
            # recovery sees the same revokes.
            _journal_append(strat_id, {
                "stage": "revoke", "strat_id": strat_id,
                "jira_key": key, "title": summary,
                "ts": _now_iso()}, artifacts_dir)
            print(f"  Revoked journal record for {key}")

            _clear_parent(server, user, token, key)
            print(f"  Unlinked {key} from {strat_id}")
            cleaned += 1
        except Exception as e:
            print(f"  ERROR on {key}: {e}", file=sys.stderr)
            errors += 1

    if not dry_run and cleaned > 0 and errors == 0:
        try:
            remove_labels(server, user, token, strat_id,
                          [target["processed_label"]])
            print(f"  Removed {target['processed_label']} label "
                  f"from {strat_id}")
        except Exception as e:
            print(f"  ERROR removing label from {strat_id}: {e}",
                  file=sys.stderr)
            errors += 1
    elif dry_run:
        print(f"  [DRY RUN] Would remove {target['processed_label']} "
              f"label from {strat_id}")

    return cleaned, errors


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("strat_ids", nargs="+", metavar="STRATEGY-ID",
                        help="Strategy IDs to clean up")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print planned actions without making changes")
    parser.add_argument("--workload",
                        help="Workload whose submission settings decide "
                             "what to clean up (ADR 0166); defaults to the "
                             "bound run's workload, then the legacy "
                             "RHAI/Epic values")
    parser.add_argument("--artifacts-dir", default="artifacts",
                        help="Artifacts tree the submission used (the "
                             "journal lives under it); the revokes are "
                             "written to the same tree so submit's "
                             "recovery sees them (default: artifacts)")
    args = parser.parse_args()

    try:
        from workload import load_registry, select_workload, current_workload
        if args.workload:
            workload = select_workload(
                args.workload, registry=load_registry())
        else:
            workload = current_workload()
    except (SystemExit, ValueError) as e:
        # ValueError: a registry that cannot load or an unknown workload
        # id (load_registry/select_workload raise it) — fail closed the
        # same way current_workload's SystemExit does (AISDLC-991 WI-11,
        # danmacpherson + bot Lows).
        print(f"workload resolution failed: {e}", file=sys.stderr)
        sys.exit(2)
    target = _resolve_target(workload)

    id_re = re.compile(target["id_pattern"])
    for sid in args.strat_ids:
        if not id_re.fullmatch(sid):
            parser.error(f"Invalid strategy ID for "
                         f"{target['id_pattern']}: {sid}")

    print(f"Target: project={target['project']} "
          f"type={target['issue_type']} "
          f"label={target['created_label']}"
          + (f" (workload: {workload['id']})" if workload else " (legacy)"))

    server, user, token = require_env()
    if not all([server, user, token]):
        print("Error: JIRA_SERVER, JIRA_USER, and JIRA_TOKEN env vars "
              "required (needed even for --dry-run to query Jira).",
              file=sys.stderr)
        sys.exit(1)

    total_cleaned = 0
    total_errors = 0

    for strat_id in args.strat_ids:
        print(f"\n{'='*60}")
        print(f"Cleanup: {strat_id}")
        print(f"{'='*60}")

        cleaned, errors = cleanup_strategy(
            server, user, token, strat_id, target, args.dry_run,
            artifacts_dir=args.artifacts_dir)
        total_cleaned += cleaned
        total_errors += errors

    print(f"\n{'='*60}")
    print(f"Summary: {total_cleaned} epics cleaned, "
          f"{total_errors} errors")
    if total_errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
