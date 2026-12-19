#!/usr/bin/env python3
"""Check epic components against the canonical RHAI component list.

Runs before submission so a non-canonical component name can be corrected
while the decomposition is still being reviewed and revised. submit.py
strips any name not in .context/rhai-components.txt and adds the
epic-creator-needs-component label; this check catches those names earlier
and suggests the closest canonical names.

An epic for which no canonical component fits sets `needs_component=true`
in its frontmatter. That is an explicit request for human review, not an
error: submit.py leaves the Jira component unset and adds
epic-creator-needs-component.

Usage:
    python3 scripts/check_components.py [--artifacts-dir DIR] RHAISTRAT-ID ...

Exit codes:
    0  every epic component is canonical or explicitly flagged
       (also when the component list is missing: validation is skipped)
    1  at least one epic needs a component correction
    2  usage error
"""

import argparse
import difflib
import glob
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import read_frontmatter

COMPONENTS_PATH = os.path.join(".context", "rhai-components.txt")

MAX_SUGGESTIONS = 3

STATUS_VALID = "valid"
STATUS_INVALID = "invalid"
STATUS_FLAGGED = "needs_component"
STATUS_CONFLICT = "conflict"
STATUS_BAD_FLAG = "bad_flag"


def load_components(path=None):
    """Return the set of canonical component names, or None if missing.

    The bound workload's planning.components.file wins (qodo #18): the
    review-side check must grade against the same list submit validates
    with, or a valid component gets flagged and then stripped. Absent a
    bound workload the station default stands. Shared loader
    (AISDLC-991 WI-16): a declared-but-missing or unsafe path is a hard
    error here exactly as it is in submit — the two sides can never
    silently disagree about which list is in force.
    """
    from workload import load_component_list, read_component_file
    if path is not None:
        return read_component_file(path)
    try:
        from workload import current_workload
        declared = ((((current_workload() or {})
                      .get("planning") or {})
                     .get("components") or {}).get("file"))
    except SystemExit:
        raise
    except Exception:
        # Workload RESOLUTION failed unexpectedly: fall back to the
        # station default rather than skipping validation entirely.
        declared = None
    # The list load itself is NOT in the fallback handler (qodo review,
    # AISDLC-991 WI-16): a declared file that exists but cannot be read
    # must fail here exactly as it does in submit — silently switching
    # to the station default would grade the review against a different
    # list than submission validates with.
    return load_component_list(declared, COMPONENTS_PATH)


def _exact_matches(name, by_lower):
    """Canonical names that match `name` exactly, ignoring case.

    Also tries the name with any parenthetical removed, and the
    parenthetical text itself. These are high-confidence matches.
    """
    matches = []

    def add(comp):
        if comp and comp not in matches:
            matches.append(comp)

    add(by_lower.get(name.lower()))
    stripped = re.sub(r"\s*\([^)]*\)", "", name).strip().lower()
    add(by_lower.get(stripped))
    for inner in re.findall(r"\(([^)]*)\)", name):
        add(by_lower.get(inner.strip().lower()))
    return matches


def _by_lower(valid_components):
    by_lower = {}
    for comp in sorted(valid_components):
        by_lower.setdefault(comp.lower(), comp)
    return by_lower


def _contains_token(haystack, needle):
    """True if `needle` occurs in `haystack` on token boundaries.

    Hyphens and spaces count as boundaries ("automl" is in "automl BFF",
    "llm-d" is in "llm-d-kv-cache"), but "rag" is not in "storage".
    """
    return re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])",
                     haystack) is not None


def confident_suggestion(name, valid_components):
    """Return the canonical name that `name` matches exactly, or None.

    Case-insensitive exact and parenthetical matches only. Containment and
    fuzzy matches are candidates to verify, not safe to apply blindly.
    """
    name = (name or "").strip()
    if not name or not valid_components:
        return None
    matches = _exact_matches(name, _by_lower(valid_components))
    return matches[0] if matches else None


def suggest_components(name, valid_components, limit=MAX_SUGGESTIONS):
    """Return up to `limit` canonical names closest to `name`, best first.

    Tries, in order: a case-insensitive exact match, the name with any
    parenthetical removed (and the parenthetical text itself), canonical
    names contained in the name or containing it on token boundaries
    (longest first), and finally fuzzy string similarity.
    """
    name = (name or "").strip()
    if not name or not valid_components:
        return []
    by_lower = _by_lower(valid_components)

    suggestions = list(_exact_matches(name, by_lower))

    def add(comp):
        if comp and comp not in suggestions:
            suggestions.append(comp)

    lower = name.lower()
    stripped = re.sub(r"\s*\([^)]*\)", "", name).strip().lower()

    # Containment needs a minimum length so short names like "AI" do not
    # match almost everything, and token boundaries so "RAG" does not match
    # "Storage".
    contained = [
        comp for comp_lower, comp in by_lower.items()
        if len(comp_lower) >= 3 and (_contains_token(lower, comp_lower)
                                     or (len(lower) >= 3
                                         and _contains_token(comp_lower,
                                                             lower)))]
    for comp in sorted(contained, key=lambda c: (-len(c), c)):
        add(comp)

    for match in difflib.get_close_matches(
            stripped or lower, list(by_lower), n=limit, cutoff=0.6):
        add(by_lower[match])

    return suggestions[:limit]


def check_component(component, needs_component, valid_components):
    """Classify one epic's component.

    Returns (status, suggestions), where status is one of:
      valid            component is in the canonical list
      invalid          component is not canonical and not flagged
      needs_component  flagged: no canonical component fits (human review)
      conflict         flagged, but the component is canonical
      bad_flag         needs_component is present but not a bool

    The component name is matched exactly, as submit.py matches it: a name
    with stray whitespace is invalid here because submit.py would drop it.
    """
    if needs_component is not None and not isinstance(needs_component, bool):
        return STATUS_BAD_FLAG, []
    component = component if isinstance(component, str) else ""
    in_list = component in valid_components
    if needs_component:
        return (STATUS_CONFLICT if in_list else STATUS_FLAGGED), []
    if in_list:
        return STATUS_VALID, []
    return STATUS_INVALID, suggest_components(component, valid_components)


def find_epic_files(artifacts_dir, strat_id):
    """Return main-plan and branch epic files for a strategy, sorted."""
    pattern = os.path.join(artifacts_dir, "epic-tasks",
                           f"{strat_id}-*E[0-9][0-9][0-9].md")
    return sorted(glob.glob(pattern))


def check_strategy(artifacts_dir, strat_id, valid_components):
    """Check every epic file of a strategy.

    Returns a list of dicts with path, epic_id, component, status and
    suggestions.
    """
    results = []
    for path in find_epic_files(artifacts_dir, strat_id):
        data, _ = read_frontmatter(path)
        component = data.get("component")
        status, suggestions = check_component(
            component, data.get("needs_component"), valid_components)
        results.append({
            "path": path,
            "epic_id": data.get("epic_id") or os.path.basename(path)[:-3],
            "component": component if isinstance(component, str) else "",
            "needs_component": data.get("needs_component"),
            "status": status,
            "suggestions": suggestions,
            "confident": bool(suggestions) and suggestions[0]
            == confident_suggestion(component, valid_components),
        })
    return results


def format_result(result):
    """Return an actionable message for a result, or None if valid."""
    epic_id = result["epic_id"]
    component = result["component"]
    path = result["path"]
    status = result["status"]
    if status == STATUS_INVALID:
        lines = [f"INVALID {epic_id}: component {component!r} is not in "
                 f"{COMPONENTS_PATH}."]
        if result["suggestions"]:
            names = ", ".join(repr(s) for s in result["suggestions"])
            if result.get("confident"):
                lines.append(f"  Closest canonical names: {names}")
                lines.append("  Fix: " + shlex.join(
                    ["python3", "scripts/frontmatter.py", "set", path,
                     f"component={result['suggestions'][0]}"]))
            else:
                lines.append(f"  Candidates (verify scope): {names}")
        else:
            lines.append("  No close canonical name found. Pick the owning "
                         "or parent-level component from the list.")
        lines.append("  If no canonical component fits: " + shlex.join(
            ["python3", "scripts/frontmatter.py", "set", path,
             "needs_component=true"]))
        return "\n".join(lines)
    if status == STATUS_CONFLICT:
        return (f"CONFLICT {epic_id}: needs_component=true but component "
                f"{component!r} is canonical.\n"
                "  Fix: " + shlex.join(
                    ["python3", "scripts/frontmatter.py", "set", path,
                     "needs_component=false"]))
    if status == STATUS_BAD_FLAG:
        return (f"BAD FLAG {epic_id}: needs_component is "
                f"{result['needs_component']!r}, expected true or false "
                f"(submit.py would skip this epic and continue).\n"
                "  Fix: " + shlex.join(
                    ["python3", "scripts/frontmatter.py", "set", path,
                     "needs_component=true"]) + " or needs_component=false")
    if status == STATUS_FLAGGED:
        return (f"FLAGGED {epic_id}: needs_component=true (component "
                f"{component!r}). Jira component will be left unset and "
                f"epic-creator-needs-component added for human review.")
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("strat_ids", nargs="+", metavar="RHAISTRAT-ID",
                        help="Strategy IDs whose epics to check")
    parser.add_argument("--artifacts-dir", default="artifacts",
                        help="Artifacts directory (default: artifacts)")
    args = parser.parse_args(argv)

    valid_components = load_components()
    if valid_components is None:
        print(f"WARNING: {COMPONENTS_PATH} not found — component check "
              f"skipped (run scripts/fetch_components.py to populate)",
              file=sys.stderr)
        return 0

    counts = {STATUS_VALID: 0, STATUS_INVALID: 0, STATUS_FLAGGED: 0,
              STATUS_CONFLICT: 0, STATUS_BAD_FLAG: 0}
    for strat_id in args.strat_ids:
        for result in check_strategy(args.artifacts_dir, strat_id,
                                     valid_components):
            counts[result["status"]] += 1
            message = format_result(result)
            if message:
                print(message)

    print(f"Component check: {counts[STATUS_VALID]} valid, "
          f"{counts[STATUS_INVALID]} invalid, "
          f"{counts[STATUS_CONFLICT]} conflicting, "
          f"{counts[STATUS_FLAGGED]} flagged for human review, "
          f"{counts[STATUS_BAD_FLAG]} with a non-bool needs_component")
    return 1 if (counts[STATUS_INVALID] or counts[STATUS_CONFLICT]
                 or counts[STATUS_BAD_FLAG]) else 0


if __name__ == "__main__":
    sys.exit(main())
