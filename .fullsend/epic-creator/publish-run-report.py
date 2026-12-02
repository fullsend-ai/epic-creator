#!/usr/bin/env python3
"""Host-side publication boundary for the epic-creator run report.

The pipeline's REPORT phase writes artifacts/decompose-runs/<start>.yaml from
the summaries and reviews on disk at that instant.  Background agents may
still rewrite those artifacts after the pipeline reaches DONE (a late
decompose/revise write), which leaves the report contradicting them.  This
script runs from the post-script, after the sandbox has exited and no
writer can still be running.  It regenerates the report from the settled
artifacts and verifies it, so the published report always agrees with the
published artifacts, including when the dispatcher reached DONE with
``set-phase DONE`` and never ran REPORT.

Trust model: this runs on the host with the runner environment in scope, and
the checkout is agent-writable.  It therefore only READS files from the
checkout as data (yaml.safe_load).  It never imports, executes or cd's into
anything from it, and it refuses symlinks anywhere on the paths it reads or
writes.  The row logic intentionally duplicates scripts/generate_run_report.py
build_row(); tests/test_run_report.py pins the two to the same output.

Usage: publish-run-report.py <checkout-dir>
Exit 0 on success; non-zero (with any stale report removed) otherwise.
"""

import os
import re
import stat
import sys
import tempfile
from datetime import datetime, timezone

import yaml

STRAT_ID_RE = re.compile(r"^RHAISTRAT-\d+$")
START_FMT = "%Y-%m-%dT%H:%M:%SZ"
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?\n)---\s*\n", re.DOTALL)


class ReportError(Exception):
    pass


def _lstat_path(root, rel):
    """Return the real path for root/rel, refusing symlinks on every part."""
    path = root
    for part in rel.split("/"):
        path = os.path.join(path, part)
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(mode):
            raise ReportError(f"{rel}: symlink in path, refusing to read")
    return path


def _read_text(root, rel):
    """Read a regular file as text, or None if absent."""
    path = _lstat_path(root, rel)
    if path is None:
        return None
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ReportError(f"{rel}: not a regular file")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, encoding="utf-8") as f:
        return f.read()


def _frontmatter(root, rel):
    """Frontmatter dict of an existing artifact; None if the file is absent."""
    try:
        text = _read_text(root, rel)
    except UnicodeDecodeError as exc:
        raise ReportError(f"{rel}: not valid UTF-8") from exc
    if text is None:
        return None
    match = FRONTMATTER_RE.match(text)
    try:
        data = yaml.safe_load(match.group(1)) if match else None
    except yaml.YAMLError as exc:
        raise ReportError(f"{rel}: unparseable frontmatter") from exc
    if not isinstance(data, dict) or not data:
        raise ReportError(f"{rel}: missing or malformed frontmatter")
    return data


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _type_name(value):
    """Name a rejected value's type; never repr it.

    yaml.safe_load keeps aliases as shared references, so repr()/str() of a
    nested-alias payload expands the graph as a tree (exponential time and
    memory).  Diagnostics about agent-written values name only the type.
    """
    return type(value).__name__


def build_row(root, strat_id):
    entry = {"strat_id": strat_id, "status": "missing"}
    decomp = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
    review = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"

    data = _frontmatter(root, decomp)
    if data is not None:
        if "epic_count" in data:
            if not _is_int(data["epic_count"]):
                raise ReportError(
                    f"{decomp}: epic_count must be an integer, got"
                    f" {_type_name(data['epic_count'])}")
            entry["epic_count"] = data["epic_count"]
        entry["status"] = "decomposed"

    data = _frontmatter(root, review)
    if data is not None:
        if data.get("error"):
            # A str is a leaf, so copying it cannot expand an alias graph.
            if not isinstance(data["error"], str):
                raise ReportError(
                    f"{review}: error must be a string, got"
                    f" {_type_name(data['error'])}")
            entry["status"] = "error"
            entry["error"] = data["error"]
        else:
            if entry["status"] == "missing":
                raise ReportError(
                    f"{review}: review has no decomposition summary")
            if not _is_int(data.get("score")):
                raise ReportError(
                    f"{review}: score must be an integer, got"
                    f" {_type_name(data.get('score'))}")
            entry["status"] = ("passed" if data.get("pass") is True
                               else "failed")
            entry["score"] = data["score"]
    return entry


def load_inputs(root):
    """Return (start_time, batch_size, ids) from the pipeline state."""
    text = _read_text(root, "tmp/pipeline-state.yaml")
    if text is None:
        raise ReportError("no pipeline state to publish a report for")
    try:
        state = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ReportError("pipeline state is not parseable YAML") from exc
    if not isinstance(state, dict):
        raise ReportError("pipeline state is not a mapping")
    if state.get("phase") != "DONE":
        phase = state.get("phase")
        shown = phase[:40] if isinstance(phase, str) else _type_name(phase)
        raise ReportError(f"pipeline phase is not DONE (got {shown!r})")
    start = state.get("start_time")
    try:
        valid = (isinstance(start, str)
                 and datetime.strptime(start, START_FMT).strftime(START_FMT)
                 == start)
    except ValueError:
        valid = False
    if not valid:
        raise ReportError("pipeline state has an invalid start_time")
    batch_size = state.get("batch_size", 25)
    if not _is_int(batch_size):
        raise ReportError("pipeline state has a non-integer batch_size")

    ids_text = _read_text(root, "tmp/pipeline-all-ids.txt")
    if ids_text is None:
        raise ReportError("tmp/pipeline-all-ids.txt is missing")
    ids = [line.strip() for line in ids_text.splitlines() if line.strip()]
    if not ids:
        raise ReportError("no strategy IDs to report on")
    bad = [i for i in ids if not STRAT_ID_RE.match(i)]
    if bad:
        raise ReportError(f"invalid strategy IDs: {bad!r}")
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ReportError(f"duplicate strategy IDs: {dupes!r}")
    return start, batch_size, ids


def write_report(root, rel, report):
    """Atomically write the report via a unique same-directory temp file."""
    directory = _lstat_path(root, os.path.dirname(rel))
    if directory is None:
        parent = _lstat_path(root, "artifacts")
        if parent is None or not os.path.isdir(parent):
            raise ReportError("artifacts/ directory is missing")
        directory = os.path.join(root, os.path.dirname(rel))
        os.mkdir(directory)
    path = os.path.join(root, rel)
    fd, tmp_path = tempfile.mkstemp(
        dir=directory, prefix=os.path.basename(rel) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            yaml.dump(report, f, default_flow_style=False, sort_keys=False)
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None and not stat.S_ISREG(mode):
            raise ReportError(f"{rel} exists and is not a regular file")
        os.replace(tmp_path, path)
    except BaseException:
        if os.path.lexists(tmp_path):
            os.remove(tmp_path)
        raise


def publish(root):
    start, batch_size, ids = load_inputs(root)
    rel = f"artifacts/decompose-runs/{start.replace(':', '-')}.yaml"
    rows = [build_row(root, strat_id) for strat_id in ids]
    report = {
        "started": start,
        "completed": datetime.now(timezone.utc).strftime(START_FMT),
        "batch_size": batch_size,
        "total": len(ids),
        "results": rows,
    }
    write_report(root, rel, report)
    # Verify what was actually written against the artifacts, re-read.
    text = _read_text(root, rel)
    written = yaml.safe_load(text)
    current = [build_row(root, strat_id) for strat_id in ids]
    if (not isinstance(written, dict) or written.get("results") != current
            or written.get("total") != len(ids)):
        raise ReportError(f"{rel} disagrees with the artifacts after writing")
    return rel


def main(argv):
    if len(argv) != 2:
        print(f"usage: {argv[0]} <checkout-dir>", file=sys.stderr)
        return 2
    root = os.path.abspath(argv[1])
    try:
        rel = publish(root)
    except (ReportError, OSError) as exc:
        print(f"FAIL: cannot publish a consistent run report: {exc}",
              file=sys.stderr)
        # Never leave a report that was not verified against the artifacts.
        try:
            stale = _lstat_path(root, "tmp/pipeline-state.yaml")
            state = yaml.safe_load(_read_text(root, "tmp/pipeline-state.yaml"))
            start = state.get("start_time") if stale and state else None
            if isinstance(start, str) and re.fullmatch(
                    r"[0-9TZ:-]+", start):
                path = _lstat_path(
                    root,
                    f"artifacts/decompose-runs/{start.replace(':', '-')}.yaml")
                if path is not None:
                    os.remove(path)
        except Exception:  # best-effort cleanup; the failure above stands
            pass
        return 1
    print(f"Run report {rel} regenerated from the settled artifacts")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
