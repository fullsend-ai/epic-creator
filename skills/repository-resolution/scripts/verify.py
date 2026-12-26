#!/usr/bin/env python3
"""Verify a repository resolution result before it is accepted (ADR-0176).

Usage:
    python3 verify.py --manifest <manifest.json> --request <request.json> --result <result.json>

Checks, all deterministic:
- schema: the result matches the output contract (resolved or unresolved);
- Phase 1: the recorded hints match a fresh Phase 1 lookup for the request;
  confirmed and overridden hints, and unresolved candidates, come from them;
- citations: every quote exists verbatim in a file of an architecture
  source's pinned snapshot, inside that source's declared paths;
- universe: only when the group declares one, every repository is in it.

Nothing else is checked (ADR 0184): the resolver's judgment — including
group reading conventions such as which fork level a group means — is
reviewed downstream, not verified here.

Exit codes:
    0  the result is valid
    1  the result is invalid — the resolver may fix its result and retry
    2  configuration or source failure — stop and report; not a result problem
"""

import argparse
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lookup import (ResolutionError, load_universe, parse_repo, phase1_hints,  # noqa: E402
                    read_request, repo_str)
from sources import (SourceConfigError, SourceError, canonical_path,  # noqa: E402
                     read_manifest)

RESULT_SCHEMA = Path(__file__).resolve().parent.parent / "schema" / "result.schema.json"


def _schema_errors(result):
    try:
        import jsonschema
    except ImportError as e:
        # A missing dependency is a configuration failure (exit 2), not an
        # invalid result (exit 1) — otherwise the agent retries a valid
        # result forever.
        raise SourceConfigError(
            "jsonschema is required to validate results") from e
    schema = json.loads(RESULT_SCHEMA.read_text())
    validator = jsonschema.Draft202012Validator(schema)
    if validator.is_valid(result):
        return []
    # oneOf hides the useful message; validate against the branch the status names.
    branch = {"resolved": "resolved", "unresolved": "unresolved"}.get(
        result.get("status") if isinstance(result, dict) else None)
    if branch:
        sub = dict(schema["$defs"][branch], **{"$defs": schema["$defs"]})
        errors = jsonschema.Draft202012Validator(sub).iter_errors(result)
    else:
        errors = validator.iter_errors(result)
    return [f"schema: {'/'.join(str(p) for p in e.path) or '<root>'}: {e.message}"
            for e in sorted(errors, key=lambda e: list(e.path))] or \
        ["schema: result does not match the output contract"]


def _check_citation(manifest, root, evidence, where):
    """Return an error string, or None when the quote exists verbatim."""
    sources = {s["id"]: s for s in manifest["sources"]}
    source = sources.get(evidence["source"])
    if source is None or source["role"] != "architecture":
        return (f"{where}: source {evidence['source']!r} is not an architecture "
                "source; only architecture sources can justify an assignment")
    try:
        rel = canonical_path(evidence["path"])
    except SourceConfigError:
        return f"{where}: path {evidence['path']!r} is not a canonical relative path"
    if not any(rel == p or rel.startswith(p + "/") for p in source["paths"]):
        return f"{where}: path {rel!r} is outside the declared paths of {source['id']!r}"
    snapshot = (Path(root) / source["snapshot"]).resolve()
    target = (snapshot / rel).resolve()
    if not target.is_relative_to(snapshot) or not target.is_file():
        return f"{where}: file {rel!r} is not in the pinned snapshot"
    text = target.read_bytes().decode("utf-8", errors="replace")
    if evidence["quote"] not in text:
        return (f"{where}: quote not found verbatim in {rel} at "
                f"{source['sha'][:12]}")
    return None


def _universe(manifest, root):
    """The group's declared repositories as coordinate strings, or None.

    Delegates to lookup.load_universe: None when the group declares no
    universe — the repo-real check is then not applied.
    """
    return load_universe(manifest, root)


def verify(manifest, root, request, result):
    """Return a list of result errors (empty when valid).

    Raises ResolutionError or SourceError for configuration/source failures.
    """
    errors = _schema_errors(result)
    if errors:
        return errors

    expected_phase1 = phase1_hints(manifest, root, request.get("components"))
    expected_phase1.pop("unmapped_components", None)
    if result["phase1"] != expected_phase1:
        errors.append(f"phase1: recorded {result['phase1']} but the lookup gives "
                      f"{expected_phase1}")
    hints = set(expected_phase1.get("hints", []))

    if result["status"] == "unresolved":
        # Candidates may be Phase 1 hints or repositories named by
        # conflicting architecture evidence; either way they must be real
        # repositories, never invented names.
        universe = _universe(manifest, root)
        if universe is not None:
            unknown = sorted(c for c in result["candidates"]
                             if repo_str(*parse_repo(c)) not in universe)
            if unknown:
                errors.append(f"candidates: {unknown} are not in the declared universe")
        for i, ev in enumerate(result["evidence"]):
            error = _check_citation(manifest, root, ev, f"evidence[{i}]")
            if error:
                errors.append(error)
        return errors

    repos = result["repositories"]
    coordinates = []
    for i, repo in enumerate(repos):
        try:
            coordinates.append(repo_str(repo["server"], repo["org"], repo["name"]))
        except ResolutionError as e:
            errors.append(f"repositories[{i}]: {e}")
            continue
    duplicates = sorted({c for c in coordinates if coordinates.count(c) > 1})
    if duplicates:
        errors.append(f"repositories: duplicate repositories {duplicates}")

    for i, repo in enumerate(repos):
        where = f"repositories[{i}]"
        try:
            coordinate = repo_str(repo["server"], repo["org"], repo["name"])
        except ResolutionError:
            continue
        if repo["hint"] == "confirmed" and coordinate not in hints:
            errors.append(f"{where}: marked confirmed but it is not a Phase 1 hint")
        if repo["hint"] == "none" and coordinate in hints:
            errors.append(f"{where}: is a Phase 1 hint; mark it confirmed")
        for j, ev in enumerate(repo["evidence"]):
            error = _check_citation(manifest, root, ev, f"{where} evidence[{j}]")
            if error:
                errors.append(error)

    for i, override in enumerate(result["overridden_hints"]):
        try:
            override_repo = repo_str(*parse_repo(override["repo"]))
        except ResolutionError as e:
            errors.append(f"overridden_hints[{i}]: {e}")
            continue
        if override_repo not in hints:
            errors.append(f"overridden_hints[{i}]: {override_repo!r} is not a "
                          "Phase 1 hint")
        if override_repo in coordinates:
            errors.append(f"overridden_hints[{i}]: {override_repo!r} is also "
                          "returned as a repository")
    overridden = set()
    for o in result["overridden_hints"]:
        try:
            overridden.add(repo_str(*parse_repo(o["repo"])))
        except ResolutionError:
            pass
    unhandled = sorted(hints - set(coordinates) - overridden)
    if unhandled:
        errors.append(f"phase1: hints {unhandled} are neither confirmed nor overridden")

    universe = _universe(manifest, root)
    if universe is not None:
        outside = sorted(set(coordinates) - universe)
        if outside:
            errors.append(f"universe: {outside} are not in the group's declared repositories")
    return errors


def load_result(path):
    """Read a result file, raising ValueError with a clean message.

    Public so consumers (repository_resolution.py) read results through
    the same contract: an unreadable result is an invalid result, never
    a crash or a configuration failure.
    """
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read {path}: {e}") from e


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--result", required=True)
    args = parser.parse_args(argv)

    try:
        manifest, root = read_manifest(args.manifest)
        request = read_request(args.request)
        try:
            result = load_result(args.result)
            errors = verify(manifest, root, request, result)
        except ValueError as e:
            result, errors = None, [f"result: {e}"]
    except (ResolutionError, SourceError) as e:
        print(f"ERROR [{e.kind}]: {e}", file=sys.stderr)
        print("This is a configuration or source failure, not a result problem. "
              "Stop and report it.", file=sys.stderr)
        return 2

    if errors:
        print("INVALID: the result does not pass verification:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"OK: {result['status']} result verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
