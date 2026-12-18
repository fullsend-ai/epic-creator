#!/usr/bin/env python3
"""Generate run report for a decomposition pipeline run.

Each result row is derived from the same artifacts the rest of the pipeline
treats as authoritative: ``epic_count`` from the decomposition summary
frontmatter, ``status``/``score``/``error`` from the review frontmatter.

The report must never contradict those artifacts.  After writing, the
artifacts are re-read and compared to the written rows; if a summary or
review changed while the report was being built, the report is rebuilt.
If it still disagrees after the retries, the script fails instead of
publishing a stale report.

``--check`` validates an existing report against the current artifacts
without rewriting it (exit 1 on any mismatch or a missing report).
"""

import argparse
import os
import re
import stat
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import read_frontmatter

MAX_WRITE_ATTEMPTS = 3
ROW_FIELDS = ("status", "epic_count", "score", "error")
STRAT_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
# Widened with ADR 0166 (qodo #4): project keys are a workload choice;
# the pipeline's artifacts admit any tracker-shaped key, so the report
# must not reject them at the finish line.


class ArtifactError(Exception):
    """An artifact is missing required structure; no row can be derived."""


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _type_name(value):
    """Name a rejected value's type; never repr it (alias-graph expansion)."""
    return type(value).__name__


def _show(value, limit=60):
    """Bounded diagnostic text for an untrusted value; never repr containers.

    Scalars are shown (truncated); lists, mappings and other containers are
    named by type only, since repr() walks an alias graph as a tree.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        text = repr(value)
        return text if len(text) <= limit else text[:limit] + "..."
    return f"<{type(value).__name__}>"


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses aliases and merge keys while composing.

    PyYAML expands aliases and ``<<`` merges during construction, so a
    nested-alias report costs exponential time and memory before validation
    runs.  Deliberately duplicated from publish-run-report.py rather than
    imported: this script is agent-writable and must not couple to the
    trusted host package.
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


def _load_report_stream(stream):
    """yaml.safe_load for the agent-writable report: no aliases, no merge keys.

    Raises yaml.YAMLError for rejected input (parser recursion included), so
    check_report reports it as an unparseable report.
    """
    try:
        return yaml.load(stream, Loader=_NoAliasLoader)
    except RecursionError as exc:
        raise yaml.YAMLError("YAML nesting is too deep") from exc


def _frontmatter(path):
    """Read frontmatter of an existing artifact, or raise ArtifactError."""
    try:
        data, _ = read_frontmatter(path)
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
        raise ArtifactError(
            f"{path}: unreadable frontmatter ({type(exc).__name__})") from exc
    if not data:
        raise ArtifactError(f"{path}: missing or malformed frontmatter")
    return data


def build_row(strat_id):
    """Build one result row from the strategy's summary and review files.

    A file that is absent leaves the row at ``missing``/``decomposed``; a
    file that is present but has no usable frontmatter, or a non-integer
    ``epic_count``/``score``, raises ArtifactError instead of being turned
    into a plausible-looking row.
    """
    entry = {"strat_id": strat_id, "status": "missing"}
    decomp = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
    review = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"

    if os.path.exists(decomp):
        data = _frontmatter(decomp)
        # Copy the summary's value; never invent a default that the summary
        # does not declare.
        if "epic_count" in data:
            if not _is_int(data["epic_count"]):
                raise ArtifactError(
                    f"{decomp}: epic_count must be an integer, got"
                    f" {_type_name(data['epic_count'])}")
            entry["epic_count"] = data["epic_count"]
        entry["status"] = "decomposed"

    if os.path.exists(review):
        data = _frontmatter(review)
        if data.get("error"):
            if not isinstance(data["error"], str):
                raise ArtifactError(
                    f"{review}: error must be a string, got"
                    f" {_type_name(data['error'])}")
            entry["status"] = "error"
            entry["error"] = data["error"]
        else:
            if entry["status"] == "missing":
                raise ArtifactError(
                    f"{review}: review has no decomposition summary")
            if not _is_int(data.get("score")):
                raise ArtifactError(
                    f"{review}: score must be an integer, got"
                    f" {_type_name(data.get('score'))}")
            entry["status"] = "passed" if data.get("pass") is True else "failed"
            entry["score"] = data["score"]

    return entry


def build_results(ids):
    return [build_row(strat_id) for strat_id in ids]


def validate_ids(ids):
    """Return problems with the input ID list (empty when usable)."""
    problems = []
    for strat_id in ids:
        if not isinstance(strat_id, str) or not STRAT_ID_RE.match(strat_id):
            problems.append(f"invalid strategy ID {_show(strat_id)}")
    dupes = sorted(i for i, n in Counter(ids).items() if n > 1)
    for strat_id in dupes:
        problems.append(f"duplicate strategy ID {_show(strat_id)}")
    return problems


def find_mismatches(results, ids):
    """Compare report rows with rows rebuilt from the current artifacts.

    Returns a list of human-readable problems (empty when consistent).  Every
    strategy must have exactly one row; ``strat_id`` values must be strings.
    """
    problems = validate_ids(ids)
    if problems:
        return problems
    if not isinstance(results, list):
        return ["report 'results' is not a list"]
    by_id = {}
    for i, r in enumerate(results):
        if not isinstance(r, dict):
            problems.append(f"results[{i}] is not a mapping: {_show(r)}")
            continue
        strat_id = r.get("strat_id")
        if not isinstance(strat_id, str):
            problems.append(
                f"results[{i}] has invalid strat_id {_show(strat_id)}")
            continue
        by_id.setdefault(strat_id, []).append(r)
    expected = set(ids)
    for strat_id, rows in by_id.items():
        if strat_id not in expected:
            problems.append(
                f"{_show(strat_id)}: unexpected results row in report")
        elif len(rows) != 1:
            problems.append(
                f"{strat_id}: {len(rows)} results rows in report, expected 1")
    for strat_id in ids:
        rows = by_id.get(strat_id, [])
        if not rows:
            problems.append(f"{strat_id}: no results row in report")
            continue
        if len(rows) != 1:
            continue  # duplicate rows already reported; no unique row to compare
        row = rows[0]
        try:
            current = build_row(strat_id)
        except ArtifactError as exc:
            problems.append(f"{strat_id}: {exc}")
            continue
        for field in ROW_FIELDS:
            if row.get(field) != current.get(field):
                problems.append(
                    f"{strat_id}: report {field}={_show(row.get(field))} but"
                    f" artifacts give {_show(current.get(field))}")
    return problems


def report_path_for(start_time):
    ts = start_time.replace(":", "-")
    return f"artifacts/decompose-runs/{ts}.yaml"


def _symlinked_component(path):
    """Return the first symlinked directory on the way to *path*, or None.

    Every ancestor component is checked, not just the final directory: a
    symlinked ``artifacts/`` would otherwise route a write or delete outside
    the checkout.
    """
    parts = path.split("/")
    for i in range(1, len(parts)):
        prefix = "/".join(parts[:i])
        if os.path.islink(prefix):
            return prefix
    return None


def _refuse_symlinked_component(path):
    link = _symlinked_component(path)
    if link is not None:
        raise ArtifactError(f"{link} is a symlink; refusing to write {path}")


def _write_report(path, report):
    """Write the report atomically so readers never see a partial file.

    The data goes to a unique, exclusively created temp file in the target
    directory (concurrent writers never share it, and ``O_EXCL`` means it can
    never be a pre-planted symlink).  Before the replace, the destination and
    every directory on the way to it are verified not to be symlinks.
    """
    directory = os.path.dirname(path)
    # Check before makedirs so nothing is created through a symlinked
    # ancestor, and again after it in case a component was swapped meanwhile.
    _refuse_symlinked_component(path)
    os.makedirs(directory, exist_ok=True)
    _refuse_symlinked_component(path)
    fd, tmp_path = tempfile.mkstemp(
        dir=directory, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            yaml.dump(report, f, default_flow_style=False, sort_keys=False)
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None and not stat.S_ISREG(mode):
            raise ArtifactError(
                f"{path} exists and is not a regular file; refusing to"
                " replace it")
        os.replace(tmp_path, path)
    except BaseException:
        if os.path.lexists(tmp_path):
            os.remove(tmp_path)
        raise


def _remove_report(path):
    """Remove a (possibly stale) report so none is left unverified.

    Like writing, never follow a symlinked directory on the way to the report:
    deleting through one could remove a file outside the checkout.
    """
    link = _symlinked_component(path)
    if link is not None:
        print(f"Refusing to remove {path}: {link} is a symlink",
              file=sys.stderr)
        return
    if os.path.lexists(path):
        os.remove(path)


def _load_ids(ids):
    """Return the IDs to report on, or None when they are unavailable.

    An existing but empty IDs file means discovery succeeded and selected
    nothing (e.g. --skip-if-has-epics skipped every strategy): that is a
    valid empty list. A missing file means the IDs are unavailable.
    """
    if ids:
        return ids
    ids_file = "tmp/pipeline-all-ids.txt"
    if os.path.exists(ids_file):
        with open(ids_file) as f:
            return [line.strip() for line in f if line.strip()]
    return None


def check_report(path, ids):
    """Return problems for the report at *path* vs the current artifacts."""
    if not os.path.lexists(path):
        return [f"report {path} does not exist"]
    if os.path.islink(path) or not os.path.isfile(path):
        return [f"report {path} is not a regular file"]
    try:
        with open(path) as f:
            report = _load_report_stream(f)
    except yaml.YAMLError as exc:
        return [f"report {path} is not parseable YAML: {exc}"]
    except (OSError, UnicodeDecodeError) as exc:
        return [f"report {path} is unreadable ({type(exc).__name__})"]
    if not isinstance(report, dict):
        return [f"report {path} does not contain a mapping"]
    problems = find_mismatches(report.get("results"), ids)
    if report.get("total") != len(ids):
        problems.append(
            f"report total={_show(report.get('total'))} but {len(ids)} IDs")
    return problems


def _run_context():
    """Workload and skip context for the report header (jctanner E8).

    Both fields derive from disk state the pipeline wrote (pipeline
    state, fetch skip accounting), so a rebuilt report reproduces them:
    ``workload_id`` from tmp/pipeline-state.yaml when it exists, and
    ``skipped`` from tmp/fetch-skips.yaml when the fetch recorded skips.
    Anything absent is simply omitted — a legacy run's report keeps its
    exact former shape.
    """
    context = {}
    try:
        with open("tmp/pipeline-state.yaml") as f:
            state = yaml.safe_load(f) or {}
        if isinstance(state, dict) and state.get("workload_id"):
            context["workload_id"] = state["workload_id"]
    except (OSError, yaml.YAMLError):
        pass
    try:
        with open("tmp/fetch-skips.yaml") as f:
            skips = yaml.safe_load(f) or {}
        if isinstance(skips, dict) and any(skips.values()):
            context["skipped"] = skips
    except (OSError, yaml.YAMLError):
        pass
    return context


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-time", required=True)
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--check", action="store_true",
                        help="Validate the existing report against the"
                             " current artifacts; do not rewrite it.")
    parser.add_argument("ids", nargs="*")
    opts = parser.parse_args()

    ids = _load_ids(opts.ids)
    if ids is None:
        print("No IDs to report on", file=sys.stderr)
        sys.exit(1)

    id_problems = validate_ids(ids)
    if id_problems:
        print("Invalid strategy ID list:", file=sys.stderr)
        for p in id_problems:
            print(f"  - {p}", file=sys.stderr)
        sys.exit(1)

    report_path = report_path_for(opts.start_time)

    if opts.check:
        problems = check_report(report_path, ids)
        if problems:
            print(f"Run report {report_path} is inconsistent with the"
                  " artifacts:", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            sys.exit(1)
        print(f"Report {report_path} consistent with artifacts")
        return

    problems = []
    for _ in range(MAX_WRITE_ATTEMPTS):
        try:
            results = build_results(ids)
        except ArtifactError as exc:
            _remove_report(report_path)
            print(f"Cannot build run report: {exc}", file=sys.stderr)
            sys.exit(1)
        report = {
            "started": opts.start_time,
            "completed": datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"),
            "batch_size": opts.batch_size,
            "total": len(ids),
            "results": results,
        }
        report.update(_run_context())
        try:
            _write_report(report_path, report)
        except ArtifactError as exc:
            print(f"Cannot write run report: {exc}", file=sys.stderr)
            sys.exit(1)
        # Re-read the artifacts after publishing: a summary or review that
        # changed mid-build would otherwise leave a contradicting report.
        problems = check_report(report_path, ids)
        if not problems:
            print(f"Report written to {report_path}")
            return

    # Do not leave a report on disk that contradicts the artifacts.
    _remove_report(report_path)
    print(f"Run report {report_path} still disagrees with the artifacts"
          f" after {MAX_WRITE_ATTEMPTS} attempts (artifacts are still"
          " changing); report removed:", file=sys.stderr)
    for p in problems:
        print(f"  - {p}", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
