#!/usr/bin/env python3
"""Host-side publication boundary for the epic-creator run report.

The pipeline's REPORT phase writes artifacts/decompose-runs/<start>.yaml from
the summaries and reviews on disk at that instant.  Background agents may
still rewrite those artifacts after the pipeline reaches DONE (a late
decompose/revise write), which leaves the report contradicting them.  This
script runs from the post-script, after the sandbox has exited and no
writer can still be running.  It regenerates the report from the settled
artifacts and verifies it, so the published report always agrees with the
published artifacts, including when the state file was advanced to DONE directly and REPORT
never ran.

Trust model: this runs on the host with the runner environment in scope, and
the checkout is agent-writable.  It therefore only READS files from the
checkout as data (safe_load below: no aliases or merge keys, so a hostile
document cannot expand while parsing).  It never imports, executes or cd's
into anything from it, and it refuses symlinks anywhere on the paths it reads
or writes.  The row logic intentionally duplicates scripts/generate_run_report.py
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
# Delimiter whitespace is horizontal only: `\s*` also matches newlines, which
# lets a long blank-line run backtrack quadratically when no closing
# delimiter exists.
FRONTMATTER_RE = re.compile(r"^---[ \t\r]*\n(.*?\n)---[ \t\r]*\n", re.DOTALL)


class ReportError(Exception):
    pass


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses aliases and merge keys while composing.

    PyYAML expands aliases and ``<<`` merges during construction, so a
    nested-alias payload (a "billion laughs" document) costs exponential time
    and memory before any later check can run.  Without aliases the
    constructed graph is a tree no larger than the input, and merge keys are
    rejected too because they only exist to splice aliased mappings.  The
    check happens at the parser, so nothing is ever expanded.
    """

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed")
        return super().compose_node(parent, index)

    def flatten_mapping(self, node):
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise yaml.YAMLError("YAML merge keys are not allowed")
        super().flatten_mapping(node)


def safe_load(text):
    """yaml.safe_load for agent-writable input: no aliases, no merge keys.

    Raises yaml.YAMLError for malformed or rejected input (deep nesting that
    overflows the parser's recursion included).
    """
    try:
        return yaml.load(text, Loader=_NoAliasLoader)
    except RecursionError as exc:
        raise yaml.YAMLError("YAML nesting is too deep") from exc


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
        data = safe_load(match.group(1)) if match else None
    except yaml.YAMLError as exc:
        raise ReportError(f"{rel}: unparseable frontmatter") from exc
    if not isinstance(data, dict) or not data:
        raise ReportError(f"{rel}: missing or malformed frontmatter")
    return data


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _type_name(value):
    """Name a rejected value's type; never repr it.

    Aliases are rejected at parse time, so values are trees bounded by the
    input; naming only the type still keeps diagnostics short and bounded.
    """
    return type(value).__name__


def _count_epic_files(root, strat_id):
    """Count this strategy's epic files on disk in artifacts/epic-tasks.

    Main-plan epics are ``{ID}-ENNN.md``; branch epics are
    ``{ID}-BRANCH-<X>-ENNN.md`` — exactly the names the count writer
    (compute_dag_metrics.find_epics) accepts, so the two sides can never
    disagree on what an epic file is. Signal files carry an
    ``-ai-signals`` suffix and never count. Symlinked entries are skipped,
    not followed; a directory that cannot be enumerated fails publication
    (fail-closed) rather than bypassing the check.
    """
    # The same name rule as scripts/compute_dag_metrics.py find_epics: the
    # two must accept identical files, because the gate compares the tree
    # against the count that writer produced. tests/test_run_report.py
    # (test_epic_name_pattern_parity) keeps them in sync across CI. The
    # rule is duplicated here on purpose — the checkout is agent-writable
    # (see this file's docstring) — so never import one from the other.
    pattern = re.compile(
        rf"^{re.escape(strat_id)}-(BRANCH-[A-Z]-)?E\d{{3}}\.md\Z")
    epic_dir = os.path.join(root, "artifacts", "epic-tasks")
    count = 0
    try:
        with os.scandir(epic_dir) as entries:
            for entry in entries:
                if entry.is_symlink() and pattern.match(entry.name):
                    raise ReportError(
                        f"artifacts/epic-tasks/{entry.name} is a symlink;"
                        f" epic files must be regular files (submit.py"
                        f" follows links when reading them)")
                if entry.is_file(follow_symlinks=False) and pattern.match(
                        entry.name):
                    count += 1
    except OSError as exc:
        # Fail closed: an unreadable artifacts/epic-tasks must never
        # publish unverified (#85).
        raise ReportError(
            f"cannot enumerate artifacts/epic-tasks to verify the epic"
            f" count for {strat_id}: {exc}") from exc
    return count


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
        state = safe_load(text)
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
    # An existing but empty file means discovery succeeded and selected
    # nothing: a valid zero-strategy run (total: 0, results: []). A missing
    # file is still an error.
    ids = [line.strip() for line in ids_text.splitlines() if line.strip()]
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


def check_published_epic_files(root, rows):
    """Host-side consistency gate (#85): every decomposition's epic_count
    must match the epic files actually being published. A mismatch means a
    file was created or deleted after the summary was written — a
    self-contradicting snapshot that must never publish. This runs at the
    post-sandbox boundary, where no agent can reach it, and deliberately
    not inside build_row: build_row stays byte-identical to the
    agent-writable generate_run_report.py copy, which the pin tests hold
    to the same output."""
    for row in rows:
        expected = row.get("epic_count")
        strat_id = row.get("strat_id")
        if not isinstance(strat_id, str):
            continue
        review = _frontmatter(
            root, f"artifacts/epic-reviews/{strat_id}-decomp-review.md")
        error_and_not_passing = (
            row.get("status") == "error"
            and not (isinstance(review, dict) and review.get("pass") is True))
        if error_and_not_passing:
            # An error row whose review is not a pass is a recorded
            # failure, not a completion claim: submit.py never submits it
            # (_check_review_passed keys on `pass` alone), so its epic
            # count protects nothing downstream, and a contradiction here
            # would strand every healthy row in the batch. Error rows
            # carrying `pass: true` stay fully checked — that pairing is
            # indistinguishable from a tampered tree (#85 late-writer
            # tripwire). Stale counts on error rows remain visible in the
            # report row; they are the agent's unverified claim, not a
            # consistency guarantee.
            continue
        if not _is_int(expected):
            # A summary that reached publication without its required
            # epic_count is an invalid snapshot, not an exempt strategy:
            # only a strategy with NO decomposition summary skips the
            # comparison. That is a "missing" row, a non-passing error
            # row, or an "error" row whose review failed before any
            # summary existed (build_row reports that as status "error"
            # with no epic_count).
            if row.get("status") != "missing" and _frontmatter(
                    root,
                    f"artifacts/epic-tasks/{strat_id}-decomposition.md"
            ) is not None:
                raise ReportError(
                    f"artifacts/epic-tasks/{strat_id}-decomposition.md:"
                    f" published without an integer epic_count")
            if (isinstance(review, dict) and review.get("pass") is True
                    and _count_epic_files(root, strat_id)):
                # submit.py submits on `pass` alone; a pass:true review
                # with epic files on disk but no verifiable count would
                # reach Jira uncounted. Refuse (#85).
                raise ReportError(
                    f"artifacts/epic-tasks/{strat_id}-decomposition.md:"
                    f" review is pass:true with epic files on disk but the"
                    f" decomposition summary carries no verifiable"
                    f" epic_count; refusing to publish uncounted epics")
            continue
        on_disk = _count_epic_files(root, strat_id)
        if on_disk != expected:
            raise ReportError(
                f"artifacts/epic-tasks/{strat_id}-decomposition.md:"
                f" epic_count is {expected} but artifacts/epic-tasks"
                f" holds {on_disk} epic files for {strat_id}")


def publish(root):
    start, batch_size, ids = load_inputs(root)
    rel = f"artifacts/decompose-runs/{start.replace(':', '-')}.yaml"
    rows = [build_row(root, strat_id) for strat_id in ids]
    check_published_epic_files(root, rows)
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
    written = safe_load(text)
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
            state = safe_load(_read_text(root, "tmp/pipeline-state.yaml"))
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
