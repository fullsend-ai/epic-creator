#!/usr/bin/env python3
"""Fetch a Jira project's components and write them to disk.

Writes the canonical component list (one name per line, sorted) to the path
the workload declares. That file is read by the decomposer prompt to constrain
component selection, by check_components.py, and by submit.py to validate
before creating issues.

Which project and which path come from the bound workload's
`planning.components` (ADR 0166), the same values check_components.py and
submit.py already read. Resolution order:

    1. --project / --output, for callers that know the values but cannot bind
       a workload — bootstrap runs on the host before a workload is selected
    2. --workload <id>, read from the registry without binding it
    3. the workload bound in pipeline state, when there is one
    4. the legacy RHAI constants

Step 4 exists because bootstrap.sh calls this with no arguments and no
pipeline state. It is a silent default for one group's values and should go
once a group can be named on the host (epic-creator#186).

Set EPIC_SKIP_COMPONENT_FETCH to preserve a pre-provisioned component list.

Usage:
    python scripts/fetch_components.py
    python scripts/fetch_components.py --workload rhai-initiative
    python scripts/fetch_components.py --project KONFLUX \
        --output .context/konflux-components.txt
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from jira_utils import require_env, api_call_with_retry

# Legacy defaults: the RHAI group's values, used only when nothing names a
# workload. See the module docstring and epic-creator#186.
PROJECT = "RHAI"
OUTPUT_PATH = os.path.join(".context", "rhai-components.txt")


def _declared_components(workload_id=None):
    """Return (project, file) from a workload's planning.components, or None.

    Never fatal: this runs at bootstrap, where an unreadable registry or
    absent pipeline state is normal rather than an error.
    """
    try:
        import workload as workload_mod
    except ImportError:
        return None
    try:
        if workload_id:
            registry = workload_mod.load_registry()
            wl = registry.get(workload_id)
            if wl is None:
                raise SystemExit(
                    f"unknown workload: {workload_id}")
        else:
            wl = workload_mod.current_workload()
    except SystemExit:
        raise
    except Exception:
        return None
    declared = (((wl or {}).get("planning") or {}).get("components") or {})
    project, path = declared.get("project"), declared.get("file")
    if not project or not path:
        return None
    return project, path


def resolve_target(args):
    """Decide the project and output path, per the documented order."""
    if args.project and args.output:
        return args.project, args.output, "arguments"
    declared = _declared_components(args.workload)
    if declared:
        source = (f"workload {args.workload}" if args.workload
                  else "the bound workload")
        return args.project or declared[0], args.output or declared[1], source
    if args.project or args.output:
        return (args.project or PROJECT, args.output or OUTPUT_PATH,
                "arguments and legacy defaults")
    return PROJECT, OUTPUT_PATH, "legacy defaults"


def fetch_components(server, user, token, project):
    """Fetch all component names from a Jira project.

    Validates that names are non-empty and contain no newlines (which would
    corrupt the one-per-line file format).
    """
    components = api_call_with_retry(
        server, f"/project/{project}/components", user, token)
    names = []
    for c in components:
        name = c.get("name", "").strip()
        if not name or "\n" in name:
            print(f"  WARNING: Skipping invalid component name: {name!r}",
                  file=sys.stderr)
            continue
        names.append(name)
    return sorted(names)


def main(argv=None):
    # Default to no options rather than sys.argv: main() is called directly
    # by tests and by other modules, where sys.argv belongs to the caller.
    # The __main__ entry point below passes the real command line.
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project", help="Jira project key to fetch from")
    parser.add_argument("--output", help="path to write the component list to")
    parser.add_argument("--workload",
                        help="registry workload id whose planning.components "
                             "names the project and path")
    args = parser.parse_args([] if argv is None else argv)

    if args.output and (os.path.isabs(args.output)
                        or ".." in args.output.split(os.sep)):
        print(f"Error: --output {args.output!r} must be a relative path "
              f"without '..'", file=sys.stderr)
        sys.exit(2)

    if os.environ.get("EPIC_SKIP_COMPONENT_FETCH"):
        print("EPIC_SKIP_COMPONENT_FETCH set - skipping component fetch")
        return

    project, output_path, source = resolve_target(args)
    print(f"Fetching {project} components to {output_path} ({source})")

    server, user, token = require_env()
    if not all([server, user, token]):
        print("Error: JIRA_SERVER, JIRA_USER, and JIRA_TOKEN env vars "
              "required.", file=sys.stderr)
        sys.exit(1)

    try:
        names = fetch_components(server, user, token, project)
    except Exception as e:
        print(f"Error fetching components: {e}", file=sys.stderr)
        sys.exit(1)

    if not names:
        print(f"Error: No components fetched from {project} project.",
              file=sys.stderr)
        sys.exit(1)

    parent = os.path.dirname(output_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "w") as f:
        for name in names:
            f.write(f"{name}\n")

    print(f"Wrote {len(names)} components to {output_path}")


if __name__ == "__main__":
    main(sys.argv[1:])
