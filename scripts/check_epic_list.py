#!/usr/bin/env python3
"""Cross-check a strategy's epic files against its summary's Epic List.

The decomposition summary's Epic List table is the plan. submit.py,
compute_ai_scores.py and compute_dag_metrics.py all read the epic files on
disk instead, and epic_count is computed from those files, so an epic file
the plan no longer lists (for example, one a revision merged into another
epic but forgot to delete) would be scored, counted and created in Jira
without any mismatch showing up. This check reports:

  UNLISTED  an epic file (and its -ai-signals.md sidecar), or a leftover
            sidecar, whose epic the Epic List does not list
  MISSING   an epic the Epic List lists that has no epic file

It only reports; it never deletes. Either side can be the faulty one.

Epic List rows name epics by the ID in their filename, with or without the
strategy key: `E001`, `BRANCH-A-E003`, `RHAISTRAT-1234-E001`. The ID is
read from the table's ID column (the first header cell containing "ID"),
or from the first column when no header names one. IDs prefixed with a
different strategy key are ignored.

Usage:
    python3 scripts/check_epic_list.py [--artifacts-dir DIR] RHAISTRAT-ID ...

Exit codes:
    0  every epic file is listed and every listed epic has a file
    1  at least one mismatch, or the summary or its Epic List is missing
       or has no epic IDs (the check cannot pass without a plan)
    2  usage error
"""

import argparse
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import read_frontmatter

SIDECAR_SUFFIX = "-ai-signals"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_SEPARATOR_CELL_RE = re.compile(r"^:?-+:?$")
_ID_HEADER_RE = re.compile(r"\bid\b", re.IGNORECASE)
# An epic ID, optionally prefixed with a strategy key. The key group needs
# digits after its hyphen, so `BRANCH-A` is never taken for a key.
_EPIC_ID_RE = re.compile(
    r"(?<![A-Za-z0-9-])"
    r"(?:(?P<key>[A-Z][A-Z0-9]*-[0-9]+)-)?"
    r"(?P<epic>(?:BRANCH-[A-Z]+-)?E[0-9]{3})"
    r"(?![A-Za-z0-9])")
# An inline Markdown link: [label](destination). Only the label names an epic.
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def summary_path(artifacts_dir, strat_id):
    return os.path.join(artifacts_dir, "epic-tasks",
                        f"{strat_id}-decomposition.md")


def _epic_file_re(strat_id):
    """Match a per-epic file stem: group 1 is the epic part, group 2 the
    sidecar suffix. Anchored on the full strategy key, so the files of a
    key that merely extends it (RHAISTRAT-12 vs RHAISTRAT-1) never match."""
    return re.compile(rf"{re.escape(strat_id)}-((?:BRANCH-[A-Z]+-)?E[0-9]{{3}})"
                      rf"({re.escape(SIDECAR_SUFFIX)})?")


def find_epic_artifacts(artifacts_dir, strat_id):
    """Return {epic_id: {"epic": path or None, "sidecars": [paths]}} for every
    main-plan and branch epic file and ai-signals sidecar of a strategy."""
    epic_dir = os.path.join(artifacts_dir, "epic-tasks")
    stem_re = _epic_file_re(strat_id)
    found = {}
    for path in sorted(glob.glob(os.path.join(epic_dir, f"{strat_id}-*.md"))):
        match = stem_re.fullmatch(os.path.basename(path)[:-3])
        if not match:
            continue
        epic_id = f"{strat_id}-{match.group(1)}"
        entry = found.setdefault(epic_id, {"epic": None, "sidecars": []})
        if match.group(2):
            entry["sidecars"].append(path)
        else:
            entry["epic"] = path
    return found


def _split_row(line):
    """Cells of a markdown table row, without the outer pipes."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator(cells):
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(c.replace(" ", ""))
                               for c in cells)


def epic_list_section(body):
    """Lines of the Epic List section (under a heading containing "Epic
    List", up to the next heading of the same or a higher level), or None
    when the body has no such heading. Lines inside code fences, and the
    fence markers themselves, come back blank so a fenced example table is
    never read as part of the plan."""
    lines = body.splitlines()
    in_fence = False
    start = level = None
    for i, line in enumerate(lines):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            lines[i] = ""
            continue
        if in_fence:
            lines[i] = ""
            continue
        heading = _HEADING_RE.match(line)
        if not heading:
            continue
        depth = len(heading.group(1))
        if start is None:
            if re.search(r"\bepic\s+list\b", heading.group(2), re.IGNORECASE):
                start, level = i + 1, depth
        elif depth <= level:
            return lines[start:i]
    return None if start is None else lines[start:]


def listed_epic_ids(section_lines, strat_id):
    """Epic IDs named in the ID column of the section's tables, normalized
    to `{strat_id}-E###` / `{strat_id}-BRANCH-X-E###`."""
    listed = []
    header = None      # cells of the current table's header row
    id_col = 0
    for line in section_lines:
        if not line.strip().startswith("|"):
            header = None
            continue
        cells = _split_row(line)
        if header is None:
            header = cells
            id_col = next((i for i, c in enumerate(cells)
                           if _ID_HEADER_RE.search(c)), 0)
            # A header that is itself an ID (a table with no header row)
            # is still read as a row below.
            if not _EPIC_ID_RE.search(
                    _LINK_RE.sub(r"\1", cells[id_col]) if cells else ""):
                continue
        if _is_separator(cells) or id_col >= len(cells):
            continue
        for match in _EPIC_ID_RE.finditer(_LINK_RE.sub(r"\1", cells[id_col])):
            if match.group("key") and match.group("key") != strat_id:
                continue
            epic_id = f"{strat_id}-{match.group('epic')}"
            if epic_id not in listed:
                listed.append(epic_id)
    return listed


def check_strategy(artifacts_dir, strat_id):
    """Return (errors, unlisted, missing, listed, artifacts).

    errors: problems that prevent the comparison (no summary, no Epic List,
    no IDs in it). unlisted: epic IDs with files on disk that the Epic List
    does not list. missing: listed epic IDs with no epic file.
    """
    path = summary_path(artifacts_dir, strat_id)
    artifacts = find_epic_artifacts(artifacts_dir, strat_id)
    if not os.path.exists(path):
        return ([f"ERROR {strat_id}: decomposition summary {path} not found"],
                [], [], [], artifacts)
    try:
        _, body = read_frontmatter(path)
    except Exception as exc:  # malformed frontmatter YAML
        return ([f"ERROR {strat_id}: cannot read {path}: {exc}"],
                [], [], [], artifacts)
    section = epic_list_section(body)
    if section is None:
        return ([f"ERROR {strat_id}: {path} has no Epic List section — add "
                 f"an '## Epic List' table with one row per epic file"],
                [], [], [], artifacts)
    listed = listed_epic_ids(section, strat_id)
    if not listed:
        return ([f"ERROR {strat_id}: the Epic List in {path} names no epic "
                 f"IDs — its table needs an ID column with one row per epic "
                 f"file (E001, BRANCH-A-E003, ...)"],
                [], [], listed, artifacts)
    unlisted = [epic_id for epic_id in sorted(artifacts)
                if epic_id not in listed]
    missing = [epic_id for epic_id in listed
               if not (artifacts.get(epic_id) or {}).get("epic")]
    return [], unlisted, missing, listed, artifacts


def format_unlisted(epic_id, entry, summary):
    files = ([entry["epic"]] if entry["epic"] else []) + entry["sidecars"]
    what = "epic file" if entry["epic"] else "leftover ai-signals file"
    return "\n".join([
        f"UNLISTED {epic_id}: {what} not in the Epic List of {summary}",
        "  Files: " + ", ".join(files),
        "  Fix: delete these files if the epic was merged or removed; "
        "otherwise add the epic to the Epic List (and the DAG and HLR "
        "Traceability Matrix)",
    ])


def format_missing(epic_id, epic_dir, summary):
    expected = os.path.join(epic_dir, f"{epic_id}.md")
    return "\n".join([
        f"MISSING {epic_id}: listed in the Epic List of {summary} but "
        f"{expected} does not exist",
        "  Fix: write the epic file, or remove the row if the epic was "
        "merged or removed",
    ])


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("strat_ids", nargs="+", metavar="RHAISTRAT-ID",
                        help="Strategy IDs whose epic files to check")
    parser.add_argument("--artifacts-dir", default="artifacts",
                        help="Artifacts directory (default: artifacts)")
    args = parser.parse_args(argv)

    failed = False
    epic_dir = os.path.join(args.artifacts_dir, "epic-tasks")
    for strat_id in args.strat_ids:
        errors, unlisted, missing, listed, artifacts = check_strategy(
            args.artifacts_dir, strat_id)
        summary = summary_path(args.artifacts_dir, strat_id)
        for message in errors:
            print(message)
        for epic_id in unlisted:
            print(format_unlisted(epic_id, artifacts[epic_id], summary))
        for epic_id in missing:
            print(format_missing(epic_id, epic_dir, summary))
        epic_count = sum(1 for e in artifacts.values() if e["epic"])
        print(f"Epic list check {strat_id}: {len(listed)} listed, "
              f"{epic_count} epic files, {len(unlisted)} unlisted, "
              f"{len(missing)} missing")
        failed = failed or bool(errors or unlisted or missing)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
