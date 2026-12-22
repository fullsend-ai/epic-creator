#!/usr/bin/env python3
"""Fetch RHAI project components from Jira and write to disk.

Writes the canonical component list to .context/rhai-components.txt
(one component name per line, sorted). This file is read by the
decomposer prompt to constrain component selection, and by submit.py
to validate before creating issues.

Set EPIC_SKIP_COMPONENT_FETCH to preserve a pre-provisioned component list.

Usage:
    python scripts/fetch_components.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from jira_utils import (JiraReadError, require_env, api_call_with_retry,
                        verify_jira_auth)

PROJECT = "RHAI"
OUTPUT_PATH = os.path.join(".context", "rhai-components.txt")


def fetch_components(server, user, token):
    """Fetch all component names from the RHAI project.

    Validates that names are non-empty and contain no newlines
    (which would corrupt the one-per-line file format).
    """
    components = api_call_with_retry(
        server, f"/project/{PROJECT}/components", user, token)
    names = []
    for c in components:
        name = c.get("name", "").strip()
        if not name or "\n" in name:
            print(f"  WARNING: Skipping invalid component name: {name!r}",
                  file=sys.stderr)
            continue
        names.append(name)
    return sorted(names)


def main():
    if os.environ.get("EPIC_SKIP_COMPONENT_FETCH"):
        print("EPIC_SKIP_COMPONENT_FETCH set - skipping component fetch")
        return

    server, user, token = require_env()
    if not all([server, user, token]):
        print("Error: JIRA_SERVER, JIRA_USER, and JIRA_TOKEN env vars "
              "required.", file=sys.stderr)
        sys.exit(1)

    # Jira serves an invalid or expired token the anonymous view, so the
    # component read would fail as a misleading "no project" 404. Confirm
    # the identity first so a credentials problem is reported as one.
    try:
        verify_jira_auth(server, user, token)
    except JiraReadError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        names = fetch_components(server, user, token)
    except Exception as e:
        print(f"Error fetching components: {e}", file=sys.stderr)
        sys.exit(1)

    if not names:
        print("Error: No components fetched from RHAI project.",
              file=sys.stderr)
        sys.exit(1)

    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w") as f:
        for name in names:
            f.write(f"{name}\n")

    print(f"Wrote {len(names)} components to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
