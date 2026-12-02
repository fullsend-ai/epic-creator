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
import sys
from collections import Counter
from datetime import datetime, timezone

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import read_frontmatter

MAX_WRITE_ATTEMPTS = 3
ROW_FIELDS = ("status", "epic_count", "score", "error")


def build_row(strat_id):
    """Build one result row from the strategy's summary and review files."""
    entry = {"strat_id": strat_id, "status": "missing"}
    decomp = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
    review = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"

    if os.path.exists(decomp):
        data, _ = read_frontmatter(decomp)
        # Copy the summary's value verbatim; never invent a default that
        # the summary does not declare.
        if "epic_count" in data:
            entry["epic_count"] = data["epic_count"]
        entry["status"] = "decomposed"

    if os.path.exists(review):
        data, _ = read_frontmatter(review)
        if data.get("error"):
            entry["status"] = "error"
            entry["error"] = data["error"]
        elif data.get("pass") is True:
            entry["status"] = "passed"
            entry["score"] = data.get("score")
        else:
            entry["status"] = "failed"
            entry["score"] = data.get("score")

    return entry


def build_results(ids):
    return [build_row(strat_id) for strat_id in ids]


def find_mismatches(results, ids):
    """Compare report rows with rows rebuilt from the current artifacts.

    Returns a list of human-readable problems (empty when consistent).
    """
    problems = []
    if not isinstance(results, list):
        return ["report 'results' is not a list"]
    for i, r in enumerate(results):
        if not isinstance(r, dict):
            problems.append(f"results[{i}] is not a mapping: {r!r}")
    seen = Counter(r.get("strat_id") for r in results if isinstance(r, dict))
    expected = Counter(ids)
    for strat_id, count in seen.items():
        if strat_id not in expected:
            problems.append(f"{strat_id!r}: unexpected results row in report")
        elif count != expected[strat_id]:
            problems.append(
                f"{strat_id}: {count} results rows in report, expected"
                f" {expected[strat_id]}")
    rows = {r.get("strat_id"): r for r in results if isinstance(r, dict)}
    for strat_id in ids:
        row = rows.get(strat_id)
        if row is None:
            problems.append(f"{strat_id}: no results row in report")
            continue
        if seen[strat_id] != expected[strat_id]:
            continue  # duplicate rows already reported; no unique row to compare
        current = build_row(strat_id)
        for field in ROW_FIELDS:
            if row.get(field) != current.get(field):
                problems.append(
                    f"{strat_id}: report {field}={row.get(field)!r} but"
                    f" artifacts give {current.get(field)!r}")
    return problems


def report_path_for(start_time):
    ts = start_time.replace(":", "-")
    return f"artifacts/decompose-runs/{ts}.yaml"


def _write_report(path, report):
    """Write the report atomically so readers never see a partial file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w") as f:
        yaml.dump(report, f, default_flow_style=False, sort_keys=False)
    os.replace(tmp_path, path)


def _load_ids(ids):
    if ids:
        return ids
    ids_file = "tmp/pipeline-all-ids.txt"
    if os.path.exists(ids_file):
        with open(ids_file) as f:
            return [line.strip() for line in f if line.strip()]
    return []


def check_report(path, ids):
    """Return problems for the report at *path* vs the current artifacts."""
    if not os.path.exists(path):
        return [f"report {path} does not exist"]
    try:
        with open(path) as f:
            report = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        return [f"report {path} is not parseable YAML: {exc}"]
    if not isinstance(report, dict):
        return [f"report {path} does not contain a mapping"]
    problems = find_mismatches(report.get("results"), ids)
    if report.get("total") != len(ids):
        problems.append(
            f"report total={report.get('total')!r} but {len(ids)} IDs")
    return problems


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
    if not ids:
        print("No IDs to report on", file=sys.stderr)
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
        results = build_results(ids)
        report = {
            "started": opts.start_time,
            "completed": datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"),
            "batch_size": opts.batch_size,
            "total": len(ids),
            "results": results,
        }
        _write_report(report_path, report)
        # Re-read the artifacts after publishing: a summary or review that
        # changed mid-build would otherwise leave a contradicting report.
        problems = check_report(report_path, ids)
        if not problems:
            print(f"Report written to {report_path}")
            return

    # Do not leave a report on disk that contradicts the artifacts.
    os.remove(report_path)
    print(f"Run report {report_path} still disagrees with the artifacts"
          f" after {MAX_WRITE_ATTEMPTS} attempts (artifacts are still"
          " changing); report removed:", file=sys.stderr)
    for p in problems:
        print(f"  - {p}", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
