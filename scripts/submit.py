#!/usr/bin/env python3
"""Submit decomposed epics to Jira RHAI project.

Reads epic artifacts from artifacts/epic-tasks/, creates Epic issues in
the RHAI project, sets Blocks links for dependencies, and labels the
source RHAISTRAT.

Designed for idempotent re-runs: each epic's Jira key is written to
frontmatter immediately after creation. On re-run, epics with an
existing jira_key are skipped. If a creation fails mid-batch, re-run
picks up where it left off.

Usage:
    python scripts/submit.py [--dry-run] [--artifacts-dir DIR] RHAISTRAT-ID ...
    python scripts/submit.py [--dry-run] --all

Environment variables:
    JIRA_SERVER  Jira server URL (e.g. https://mysite.atlassian.net)
    JIRA_USER    Jira username/email
    JIRA_TOKEN   Jira API token
"""

import argparse
import json
import glob
import http.client
import os
import re
import sys

import yaml

# Ensure progress output is visible immediately in CI pipelines.
sys.stdout.reconfigure(line_buffering=True)

sys.path.insert(0, os.path.dirname(__file__))
import submission_project
from artifact_utils import (
    read_frontmatter,
    read_frontmatter_validated,
    update_frontmatter,
    ValidationError,
)
from jira_utils import (
    JiraReadError,
    safe_error_message,
    require_env,
    verify_jira_auth,
    has_existing_epics,
    add_attachment,
    add_comment,
    delete_attachment,
    delete_comment,
    adf_to_markdown,
    api_call_with_retry,
    create_issue,
    create_issue_link,
    add_labels,
    get_comments,
    get_issue,
    markdown_to_adf,
    strip_metadata,
)


# ─── Constants ────────────────────────────────────────────────────────────────

TARGET_PROJECT = "RHAI"
TARGET_ISSUE_TYPE = "Epic"

PRIORITY_MAP = {
    "P0": "Critical",
    "P1": "Major",
    "P2": "Minor",
}

STRAT_LABEL = "epic-creator-auto-decomposed"

# Link type for epic dependencies (E002 "is blocked by" E001).
DEPENDENCY_LINK_TYPE = "Blocks"



# ─── Component Validation ────────────────────────────────────────────────────

COMPONENTS_PATH = os.path.join(".context", "rhai-components.txt")


def _load_valid_components():
    """Load the canonical component list from disk.

    Returns a set of valid component names, or None if the file
    is missing (with a warning). The distinction matters: None means
    validation is unavailable (component passthrough), whereas an
    empty set would mean no valid components exist.
    """
    # The descriptor-controlled path is read as the component allowlist:
    # keep it repo-relative and traversal-free. The legacy constant is
    # trusted (and test-patchable with absolute paths).
    wl = _current_workload()
    desc_path = (((wl or {}).get("planning") or {})
                 .get("components") or {}).get("file")
    if desc_path:
        if os.path.isabs(desc_path) or ".." in desc_path.split(os.sep):
            raise SystemExit(
                f"workload components path {desc_path!r} must be relative")
        path = desc_path
    else:
        path = COMPONENTS_PATH
    if not os.path.exists(path):
        if desc_path:
            # Declared by the descriptor but absent: falling back to
            # None would silently disable the allowlist under a bound
            # workload (round-10 review). Fail the submit instead.
            raise SystemExit(
                f"workload components file {desc_path!r} does not exist")
        print(f"  WARNING: {path} not found — "
              f"run scripts/fetch_components.py to populate",
              file=sys.stderr)
        return None
    with open(path) as f:
        return {line.strip() for line in f if line.strip()}


def validate_component(component, valid_components):
    """Check if a component name is in the canonical list.

    Returns the component name if valid, or None with a warning if not.
    """
    if not valid_components:
        return None  # No list available — can't validate
    if component in valid_components:
        return component
    return None


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _build_description(body):
    """Build the Jira description from the epic markdown body.

    Strips frontmatter (already removed by read_frontmatter) and the
    ## Title section (title goes in the summary field).
    """
    lines = body.split("\n")
    result = []
    skip_title = False
    for line in lines:
        if line.strip() == "## Title":
            skip_title = True
            continue
        if skip_title:
            if line.strip().startswith("## "):
                skip_title = False
                # Fall through to append this next section header
            else:
                continue
        result.append(line)
    # Strip leading blank lines
    while result and result[0].strip() == "":
        result.pop(0)
    return "\n".join(result)


def _scan_epics(artifacts_dir, strat_id):
    """Find all epic artifact files for a given strategy.

    Returns list of (path, frontmatter_dict, body_string) sorted by epic_id.
    """
    pattern = os.path.join(artifacts_dir, "epic-tasks",
                           f"{strat_id}-E*.md")
    paths = sorted(glob.glob(pattern))
    epics = []
    for path in paths:
        # Skip decomposition summary and review files
        if "-decomposition" in path or "-decomp-review" in path:
            continue
        # Skip BRANCH files for now (conditional epics)
        if "-BRANCH-" in path:
            continue
        try:
            data, body = read_frontmatter_validated(path, "epic-task")
            epics.append((path, data, body))
        except ValidationError as e:
            print(f"  WARNING: Skipping {path}: {e}", file=sys.stderr)
    return epics


def _check_review_passed(artifacts_dir, strat_id):
    """Check if the decomposition review passed for a strategy.

    Returns (passed: bool, review_data: dict or None).
    """
    review_path = os.path.join(artifacts_dir, "epic-reviews",
                               f"{strat_id}-decomp-review.md")
    if not os.path.exists(review_path):
        return False, None
    try:
        data, _ = read_frontmatter_validated(review_path, "decomp-review")
        return data.get("pass", False), data
    except ValidationError as e:
        print(f"  WARNING: Cannot read review for {strat_id}: {e}",
              file=sys.stderr)
        return False, None


def _find_submittable_strats(artifacts_dir):
    """Find all strategies that have decompositions ready to submit.

    A strategy is submittable if it has:
    - A decomposition summary file
    - A passing review
    - Epic artifact files

    Discovery scope (qodo #6): the bound workload's id_pattern decides
    whose decompositions even exist for --all; a legacy run keeps
    main's RHAISTRAT-only discovery — widening it for descriptor runs
    must not make legacy bulk submission sweep another project's
    leftover files into Jira.
    """
    workload = _current_workload()
    if workload:
        id_pattern = ((workload.get("source") or {})
                      .get("id_pattern")
                      or r"[A-Z][A-Z0-9]*-\d+")
    else:
        id_pattern = r"RHAISTRAT-\d+"
    scope = re.compile(id_pattern)
    pattern = os.path.join(artifacts_dir, "epic-tasks",
                           "*-decomposition.md")
    strat_ids = []
    for path in sorted(glob.glob(pattern)):
        basename = os.path.basename(path)
        match = re.match(r'^(.+)-decomposition\.md$', basename)
        if match and scope.fullmatch(match.group(1)):
            strat_ids.append(match.group(1))
    return strat_ids


def _build_plan(epics, valid_components):
    """Build submission plan from epic artifacts.

    Returns list of plan entries with all fields needed for submission.
    """
    plan = []
    # Submission label conventions resolve from the bound workload
    # (ADR 0166); the literals are the legacy fallback.
    label_created = _from_workload(("submission", "labels", "created"),
                                   "epic-creator-auto-created")
    label_investigation = _from_workload(
        ("submission", "labels", "investigation"),
        "epic-creator-investigation")
    label_impl_prefix = _from_workload(
        ("submission", "labels", "implementation_prefix"),
        "epic-creator-impl-")
    label_ai_prefix = _from_workload(("submission", "labels", "ai_prefix"),
                                     "epic-creator-ai-impl-")
    label_needs_component = _from_workload(
        ("submission", "labels", "needs_component"),
        "epic-creator-needs-component")
    for path, data, body in epics:
        epic_id = data["epic_id"]
        title = data["title"]
        priority = PRIORITY_MAP.get(data["priority"], "Major")
        raw_component = data.get("component", "")
        # needs_component is the explicit "no canonical component fits"
        # signal: leave the Jira component unset for human review.
        needs_component = data.get("needs_component") is True
        # Only validate when the component cache is available (not None).
        # None means the cache file is missing — pass through the
        # frontmatter value rather than stripping valid components.
        if (needs_component and valid_components is not None
                and raw_component in valid_components):
            # Contradiction: flagged, yet the component is canonical.
            # Keep the valid component rather than silently dropping it.
            component = raw_component
            needs_component = False
            print(f"  WARNING: {epic_id} has needs_component=true but "
                  f"component {raw_component!r} is canonical — keeping "
                  f"the component", file=sys.stderr)
        elif needs_component:
            component = None
        elif valid_components is not None:
            component = validate_component(raw_component, valid_components)
        else:
            component = raw_component or None
        dependencies = data.get("dependencies", [])
        epic_type = data.get("type", "Implementation")
        jira_key = data.get("jira_key")

        # Labels — all prefixed with epic-creator- for namespace clarity
        labels = [label_created]
        if epic_type == "Investigation":
            labels.append(label_investigation)
        impl_type = data.get("implementation_type")
        if impl_type:
            labels.append(f"{label_impl_prefix}{impl_type}")
        ai_impl = data.get("ai_implementability")
        if ai_impl:
            labels.append(
                f"{label_ai_prefix}{ai_impl.lower()}")
        if needs_component:
            labels.append(label_needs_component)
            print(f"  NOTE: {epic_id} flagged needs_component "
                  f"({raw_component!r}) — component left unset for "
                  f"human review", file=sys.stderr)
        elif valid_components is not None and not component:
            labels.append(label_needs_component)
            print(f"  WARNING: {epic_id} component "
                  f"{raw_component!r} not in RHAI component list",
                  file=sys.stderr)

        plan.append({
            "epic_id": epic_id,
            "title": title,
            "priority": priority,
            "component": component,
            "raw_component": raw_component,
            "labels": labels,
            "dependencies": dependencies,
            "path": path,
            "body": body,
            "jira_key": jira_key,
            "repository_key": data.get("repository_key"),
            "repository_resolution": data.get("repository_resolution"),
        })

    return plan


def _assign_projects(plan, snapshot_root=None):
    """Set each entry's destination project (fullsend ADR 0181).

    A scalar `submission.project` gives every epic the same destination, as
    before. A lookup resolves per epic from the group's repository -> project
    map, which is why this runs after repository resolution rather than
    beside it. Fails closed: a resolved repository the map does not cover
    stops the run here, before any Jira write.
    """
    declared = _from_workload(("submission", "project"), TARGET_PROJECT)
    table = None
    if submission_project.is_lookup(declared):
        # A derived destination needs a resolved repository to derive from
        # (ADR 0181). With repository mode off there is none, and every epic
        # would quietly take the fallback project.
        from repository_resolution import repository_mode
        if not repository_mode():
            raise submission_project.ProjectResolutionError(
                "this workload resolves the submission project from each "
                "epic's repository, which requires "
                "EPIC_CREATOR_REPOSITORY_MODE=true; with it off there is no "
                "resolved repository and every epic would fall back to the "
                "default project")
        table = submission_project.load_map(declared, snapshot_root)
    for entry in plan:
        project, why = submission_project.resolve(
            declared, entry.get("repository_key"), table, entry["epic_id"])
        entry["project"] = project
        if why.startswith("default"):
            # Every use of the fallback is recorded (ADR 0181).
            print(f"  NOTE: {entry['epic_id']} -> {project} — {why}",
                  file=sys.stderr)
    return submission_project.destinations(plan)


def _destination_components(server, user, token, project, cache):
    """The component names `project` defines, or None if it defines any but
    they cannot be read. An empty set means the project has no components."""
    if project not in cache:
        try:
            raw = api_call_with_retry(
                server, f"/project/{project}/components", user, token)
        except Exception as e:
            print(f"  WARNING: could not read {project} components "
                  f"({safe_error_message(e)}) — leaving its epics' "
                  f"components as planned", file=sys.stderr)
            cache[project] = None
        else:
            cache[project] = {c.get("name", "").strip()
                              for c in (raw or [])
                              if isinstance(c, dict) and c.get("name")}
    return cache[project]


def _apply_destination_components(server, user, token, plan):
    """Re-check each epic's component against the project it will land in.

    Jira components are defined per project (fullsend ADR 0181). The
    decomposer chooses from the source project's list, which is the right
    vocabulary only when the epic lands there. Under a lookup it usually does
    not, so the component is re-checked here, at the write boundary, against
    the destination's own list:

    - the destination defines no components -> the epic is created without
      one, which is the only thing that project accepts
    - the component is not in the destination's list -> dropped and flagged
      for human review, rather than rejected by Jira mid-batch

    Both are flagged rather than fatal: a wrong component is a label a human
    can fix, while failing here would strand a reviewed plan.
    """
    label_needs_component = _from_workload(
        ("submission", "labels", "needs_component"),
        "epic-creator-needs-component")
    cache = {}
    adjusted = 0
    for entry in plan:
        component = entry.get("component")
        if not component:
            continue
        allowed = _destination_components(server, user, token,
                                          entry["project"], cache)
        if allowed is None or component in allowed:
            continue
        reason = ("defines no components" if not allowed
                  else f"does not define {component!r}")
        print(f"  NOTE: {entry['epic_id']} -> {entry['project']} "
              f"{reason}; creating it without a component",
              file=sys.stderr)
        entry["component"] = None
        if label_needs_component not in entry["labels"]:
            entry["labels"].append(label_needs_component)
        adjusted += 1
    return adjusted


def _plan_destinations(plan):
    """Every project a plan will write to.

    Falls back to the workload's single project when no entry carries an
    assigned destination — a caller that skipped _assign_projects still has
    exactly one answer. Under a lookup there is no answer, so refuse rather
    than return nothing: an empty list would silently skip the pre-write
    checks that run per destination.
    """
    assigned = submission_project.destinations(plan)
    if assigned:
        return assigned
    declared = _from_workload(("submission", "project"), TARGET_PROJECT)
    if submission_project.is_lookup(declared):
        raise ValueError(
            "plan has no assigned destinations and the workload resolves "
            "them per repository; run _assign_projects before submitting")
    return [declared]


def _print_plan(plan, strat_id, dry_run):
    """Print the submission plan table."""
    already = sum(1 for e in plan if e["jira_key"])
    remaining = len(plan) - already

    print(f"\n  {'Epic ID':<30} {'Priority':<10} {'Component':<30} "
          f"{'Status'}")
    print(f"  {'-'*80}")
    for entry in plan:
        comp_display = entry["component"] or f"({entry['raw_component']})"
        status = entry["jira_key"] or "pending"
        print(f"  {entry['epic_id']:<30} {entry['priority']:<10} "
              f"{comp_display:<30} {status}")
        if entry["dependencies"]:
            print(f"  {'':>30} blocked by: "
                  f"{', '.join(entry['dependencies'])}")

    if already:
        print(f"\n  Resume: {already} already created, "
              f"{remaining} remaining")
    print()


def _is_assignable(server, user, token, project, account_id):
    """Whether account_id can be assigned issues in `project`.

    A read-only check before the write. On any error the answer is "no":
    dropping an assignee loses metadata a human can restore, while a failed
    create stops the whole batch.
    """
    try:
        users = api_call_with_retry(
            server,
            f"/user/assignable/search?project={project}&maxResults=200",
            user, token)
    except Exception as e:
        print(f"  NOTE: could not check assignability in {project} "
              f"({safe_error_message(e)}) — creating its epics unassigned",
              file=sys.stderr)
        return False
    if not isinstance(users, list):
        return False
    return any(u.get("accountId") == account_id for u in users)


def _get_strat_assignee(server, user, token, strat_id):
    """Fetch the assignee account ID from a strategy issue.

    Returns the accountId string or None if unassigned.
    """
    try:
        issue = get_issue(server, user, token, strat_id,
                          fields=["assignee"])
        assignee = issue.get("fields", {}).get("assignee")
        if assignee:
            display = assignee.get("displayName", assignee["accountId"])
            print(f"  Strategy assignee: {display}")
            return assignee["accountId"]
        print("  Strategy assignee: (unassigned)")
        return None
    except Exception as e:
        print(f"  WARNING: Could not fetch assignee for {strat_id}: {e}",
              file=sys.stderr)
        return None


# ---------- Pipeline-local intent journal (ADR 0166, ADR 0165 shape) ----
# "backed by an atomically persisted, locally locked intent journal —
# the recovery-journal shape defined in ADR 0165, used pipeline-locally
# rather than repo-owned". Contract kept: intent is saved BEFORE the
# external create and confirmed by a receipt after verified acceptance;
# an ambiguous outcome (crash between intent and receipt) is reconciled
# before any retry, and an equally-empty search is not treated as proof
# of failure — a found issue is adopted, a provably-obsent one is
# superseded and the create proceeds with retry_ambiguous=False.


def _journal_path(strat_id, artifacts_dir="artifacts"):
    if not re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", strat_id):
        raise ValueError(f"journal: invalid strategy id {strat_id!r}")
    return os.path.join(artifacts_dir, "submission-journal",
                        f"{strat_id}.jsonl")


def _journal_append(strat_id, record, artifacts_dir="artifacts"):
    path = _journal_path(strat_id, artifacts_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = json.dumps(record, sort_keys=True, default=str) + "\n"
    # Locally locked + line-atomic: one fsync'd append under flock.
    import fcntl
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _journal_read(strat_id, artifacts_dir="artifacts"):
    path = _journal_path(strat_id, artifacts_dir)
    records = []
    if not os.path.exists(path):
        return records
    import fcntl
    with open(path, "r", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_SH)
        try:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except ValueError:
                    # A torn tail line after a crash is skipped: the
                    # ADR's fsync'd receipt is authoritative, a torn
                    # line was never confirmed.
                    continue
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return records


def _reconcile_ambiguous_intent(server, user, token, strat_id, epic_id,
                                intent, artifacts_dir="artifacts",
                                project=None):
    """ADR 0165: reconcile an ambiguous outcome BEFORE retrying.

    Returns the adopted jira_key, or None when the search proves no
    matching issue is visible (the intent is superseded and the caller
    may create fresh — create_issue's retry_ambiguous=False keeps that
    create non-blind)."""
    import urllib.parse
    from jira_utils import search_issues_page
    # JQL text fields don't support '=' — search by parent/project (supported),
    # then filter exact summary in Python. Escape project for JQL.
    jql_project = intent["project"].replace("\\", "\\\\").replace('"', '\\"')
    # Use the paginated helper: a single maxResults=20 page is not proof of absence
    # for a batch of 25 with 19 Initiative epics. Paginate until isLast.
    jql_raw = f'parent = {strat_id} AND project = {jql_project}'
    try:
        all_issues = []
        next_token = None
        while True:
            page_issues, next_token = search_issues_page(
                server, user, token, jql_raw,
                fields="summary,parent,project", max_results=50,
                next_page_token=next_token)
            all_issues.extend(page_issues)
            if next_token is None:
                break
    except Exception as e:
        # The search itself failed: reconciling is impossible, do not
        # create blind. Fail closed; the rerun reconciles again.
        raise JiraReadError(
            f"journal reconcile for {epic_id} could not search Jira: "
            f"{safe_error_message(e)}") from None
    # Filter in Python: exact summary + not the source strategy itself.
    # Parent and project are scoped by the JQL itself; this filter adds
    # only the exact-summary match (comment corrected, jctanner round-3).
    expected_title = intent["title"]
    issues = [i for i in all_issues
              if i.get("key") != strat_id
              and i.get("fields", {}).get("summary") == expected_title]
    if issues:
        # Prefer the one whose parent is the strategy; take first exact match.
        adopted = issues[0]["key"]
        _journal_append(strat_id, {"stage": "adopt", "epic_id": epic_id,
                                   "jira_key": adopted,
                                   "title": intent.get("title"),
                                   "ts": _now_iso()}, artifacts_dir)
        return adopted
    # Deviation recorded (jctanner round-3): an exhausted paginated
    # search is treated as proof of absence. Jira's search index can
    # lag a create by seconds, so a just-created issue may be briefly
    # invisible here and the intent is superseded — the fresh create
    # then risks a duplicate the rerun's reconcile will adopt. Accepted
    # trade-off: superseding keeps the strategy moving; never
    # superseding would stall it forever on an unconfirmable search.
    _journal_append(strat_id, {"stage": "supersede", "epic_id": epic_id,
                               "ts": _now_iso()}, artifacts_dir)
    return None


def _unconfirmed_intent(strat_id, epic_id, artifacts_dir="artifacts"):
    """The last intent record for an epic with no receipt/adopt after it."""
    last_intent = None
    for rec in _journal_read(strat_id, artifacts_dir):
        if rec.get("epic_id") != epic_id:
            continue
        stage = rec.get("stage")
        if stage == "intent":
            last_intent = rec
        elif stage in ("receipt", "adopt", "supersede"):
            last_intent = None
    return last_intent


def _now_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _create_epics(server, user, token, plan, strat_id, assignee_id=None, artifacts_dir="artifacts"):
    """Create epic issues in Jira. Writes jira_key to frontmatter on success.

    Stops on first failure — already-created epics (jira_key in frontmatter)
    are skipped. Returns (id_to_jira_key dict, error_count).
    """
    id_to_jira_key = {}
    errors = 0
    # The destination is per epic (ADR 0181): _assign_projects sets it on
    # every entry before this runs. Only the issue type is workload-wide.
    issue_type = _from_workload(("submission", "issue_type"),
                                TARGET_ISSUE_TYPE)
    declared = _from_workload(("submission", "project"), TARGET_PROJECT)
    # A source triager is often not assignable in the team projects epics
    # are routed to (ADR 0181). Checked once per project, not per epic, and
    # an unassignable project drops the assignee rather than failing the
    # create — _create_epics stops at the first error, so one project the
    # reporter cannot be assigned in would otherwise halt the batch.
    assignable_in = {}

    def _assignee_for(project):
        if assignee_id is None:
            return None
        if not submission_project.is_lookup(declared):
            # One destination, the workload's own: today's behaviour, and
            # no extra read per run for the groups that have always worked.
            return assignee_id
        if project not in assignable_in:
            assignable_in[project] = _is_assignable(
                server, user, token, project, assignee_id)
            if not assignable_in[project]:
                print(f"  NOTE: reporter is not assignable in {project} — "
                      f"creating its epics unassigned", file=sys.stderr)
        return assignee_id if assignable_in[project] else None

    def _destination(entry):
        """This epic's project, insisting on one under a lookup.

        A caller that did not run _assign_projects still works when the
        workload names a single project — there is only one answer. Under a
        lookup there is no safe answer, so guessing is refused rather than
        sending the epic somewhere plausible.
        """
        project = entry.get("project")
        if project:
            return project
        if submission_project.is_lookup(declared):
            raise ValueError(
                f"{entry['epic_id']}: no destination assigned and the "
                f"workload resolves it per repository; run _assign_projects "
                f"before creating epics")
        return declared

    # Seed with already-created epics from prior runs
    for entry in plan:
        if entry["jira_key"]:
            id_to_jira_key[entry["epic_id"]] = entry["jira_key"]

    for entry in plan:
        epic_id = entry["epic_id"]

        # Skip already-created epics (idempotent resume)
        if entry["jira_key"]:
            print(f"  SKIP {entry['jira_key']} <- {epic_id} "
                  f"(already created)")
            continue

        # Recover from a confirmed receipt/adopt that never made it to
        # frontmatter (crash between receipt and frontmatter update).
        # The journal is authoritative; restore the key before deciding
        # to create. Plan identity (E2): the NEWEST receipt/adopt for
        # this epic must carry this plan's title, and a later
        # unconfirmed intent defers to the reconcile step below — an old
        # plan's receipt (regenerated E00N ids after a re-decomposition)
        # is never adopted onto a new plan. Records without a title
        # (journals predating E2) keep the unconditional recovery.
        # (finding f_0a2ccbfd07ce51bf)
        if not entry["jira_key"]:
            for rec in reversed(_journal_read(strat_id, artifacts_dir)):
                if rec.get("epic_id") != epic_id:
                    continue
                stage = rec.get("stage")
                if stage == "intent":
                    # A later unconfirmed intent exists: recovery must
                    # not adopt an older receipt — reconcile decides.
                    break
                if stage in ("receipt", "adopt"):
                    if rec.get("title") and rec.get("title") != entry["title"]:
                        # Another plan's confirmed create: not ours.
                        break
                    last_key = rec.get("jira_key")
                    if last_key:
                        print(f"  Recovered {last_key} <- {epic_id} "
                              f"(from journal receipt, before frontmatter)")
                        try:
                            update_frontmatter(entry["path"],
                                               {"jira_key": last_key}, "epic-task")
                        except Exception as e:
                            print(f"  ERROR persisting recovered key {last_key} "
                                  f"for {epic_id}: {e}", file=sys.stderr)
                        entry["jira_key"] = last_key
                        id_to_jira_key[epic_id] = last_key
                    break
            if entry["jira_key"]:
                print(f"  SKIP {entry['jira_key']} <- {epic_id} "
                      f"(recovered from journal)")
                continue

        # Reconcile any ambiguous PRIOR outcome (ADR 0165) before
        # the create — checked before this iteration's own intent is
        # written, or it would detect itself:
        # a prior intent without a receipt means the run died between
        # "decided to create" and "confirmed created". Search; adopt a
        # found issue, supersede a provably-absent one.
        prior = _unconfirmed_intent(strat_id, epic_id, artifacts_dir)
        if prior is not None:
            try:
                adopted = _reconcile_ambiguous_intent(
                    server, user, token, strat_id, epic_id, prior,
                    project=_destination(entry),
                    artifacts_dir=artifacts_dir)
            except JiraReadError as e:
                print(f"  ERROR reconciling {epic_id}: {e}", file=sys.stderr)
                errors += 1
                break
            if adopted:
                print(f"  Adopted {adopted} <- {epic_id} "
                      f"(recovered from the intent journal)")
                try:
                    update_frontmatter(entry["path"],
                                       {"jira_key": adopted}, "epic-task")
                except Exception as e:
                    print(f"  ERROR persisting adopted key {adopted} "
                          f"for {epic_id}: {e}", file=sys.stderr)
                    print("  Re-run reconciles it from the journal.",
                          file=sys.stderr)
                id_to_jira_key[epic_id] = adopted
                continue
        # Then this create's intent (ADR 0166/0165): the journal entry
        # is fsync'd before the external create; a crash here is
        # recoverable instead of duplicate-prone.
        _journal_append(strat_id, {
            "stage": "intent", "strat_id": strat_id, "epic_id": epic_id,
            "title": entry["title"], "project": _destination(entry),
            "issue_type": issue_type, "parent": strat_id,
            "ts": _now_iso()}, artifacts_dir)

        try:
            # Build description ADF
            desc_md = _build_description(entry["body"])
            desc_adf = markdown_to_adf(desc_md)

            # Components list (empty if no mapping)
            components = [entry["component"]] if entry["component"] else []

            # Repository mode (ADR-0176): the canonical URL goes into the
            # configured URL field at create time; unresolved epics leave it
            # empty and get a warning comment after creation.
            repo = entry.get("repository")
            extra_fields = None
            if repo and repo["status"] == "resolved":
                extra_fields = {repo["field_id"]: repo["url"]}

            jira_key = create_issue(
                server, user, token,
                project=_destination(entry),
                issue_type=issue_type,
                summary=entry["title"],
                description_adf=desc_adf,
                priority=entry["priority"],
                labels=entry["labels"],
                components=components,
                parent_key=strat_id,
                assignee_id=_assignee_for(_destination(entry)),
                retry_ambiguous=False,
                extra_fields=extra_fields,
            )
        except Exception as e:
            print(f"  ERROR creating {epic_id}: {e}", file=sys.stderr)
            print(f"  Stopping epic creation for this strategy. "
                  f"Re-run to resume.", file=sys.stderr)
            errors += 1
            break  # Stop on first failure — don't create orphans

        # Receipt (ADR 0165): confirmed acceptance of the create. The
        # title records which plan's create was confirmed (E2): after a
        # re-decomposition regenerates the same E00N ids, an old plan's
        # receipt must not be recovered onto the new plan.
        _journal_append(strat_id, {"stage": "receipt",
                                   "epic_id": epic_id,
                                   "jira_key": jira_key,
                                   "title": entry["title"],
                                   "ts": _now_iso()}, artifacts_dir)

        # Persist jira_key to frontmatter immediately — this is the
        # durable marker that makes re-runs safe.  Separated from the
        # create_issue try-block so a frontmatter write failure doesn't
        # discard the returned jira_key (which would cause duplicates).
        try:
            update_frontmatter(entry["path"],
                               {"jira_key": jira_key}, "epic-task")
        except Exception as e:
            print(f"  ERROR persisting jira_key {jira_key} for "
                  f"{epic_id}: {e}", file=sys.stderr)
            print(f"  WARNING: Epic was created in Jira but "
                  f"frontmatter not updated. Manually set "
                  f"jira_key={jira_key} in {entry['path']} before "
                  f"re-running to avoid duplicates.",
                  file=sys.stderr)
            id_to_jira_key[epic_id] = jira_key
            errors += 1
            break  # Stop — frontmatter is out of sync

        id_to_jira_key[epic_id] = jira_key
        print(f"  Created {jira_key} <- {epic_id}: "
              f"{entry['title'][:50]}")

    return id_to_jira_key, errors


def _create_dependency_links(server, user, token, plan, id_to_jira_key):
    """Create Blocks links between epics for DAG dependencies.

    Skips links where either end wasn't created. Link creation is
    idempotent in Jira (duplicate links are harmless).
    Returns error count.
    """
    errors = 0
    for entry in plan:
        epic_id = entry["epic_id"]
        blocked_key = id_to_jira_key.get(epic_id)
        if not blocked_key:
            continue

        for dep_id in entry["dependencies"]:
            blocker_key = id_to_jira_key.get(dep_id)
            if not blocker_key:
                print(f"  WARNING: Cannot link {epic_id} -> {dep_id}: "
                      f"dependency not created", file=sys.stderr)
                continue
            try:
                # blocker "blocks" blocked:
                # inward = blocker (shows "blocks X")
                # outward = blocked (shows "is blocked by X")
                create_issue_link(
                    server, user, token,
                    type_name=_from_workload(
                        ("submission", "dependency_link_type"),
                        DEPENDENCY_LINK_TYPE),
                    inward_key=blocker_key,
                    outward_key=blocked_key,
                )
                print(f"  Linked: {blocker_key} blocks {blocked_key}")
            except Exception as e:
                print(f"  ERROR linking {blocker_key} -> {blocked_key}: "
                      f"{e}", file=sys.stderr)
                errors += 1
    return errors



def _label_strategy(server, user, token, strat_id, artifacts_dir="artifacts"):
    """Apply the processed label to the source strategy.

    The label is the bound workload's processed_label (ADR 0166); the
    constant is the legacy fallback. Returns True on success, False on
    failure.
    """
    label = _from_workload(("source", "processed_label"), STRAT_LABEL)
    try:
        add_labels(server, user, token, strat_id, [label])
        print(f"  Labeled {strat_id} with {label}")
        # No post-label bookkeeping: freshness is a CONTENT fingerprint
        # that excludes this station's own labels (strat-creator S1
        # pattern), so our label write cannot trip it and nothing needs
        # re-anchoring.
        return True
    except Exception as e:
        print(f"  ERROR labeling {strat_id}: {e}", file=sys.stderr)
        return False


def _get_existing_attachments(server, user, token, jira_key):
    """Return dict of {filename: attachment_id} for a Jira issue."""
    issue = get_issue(server, user, token, jira_key,
                      fields=["attachment"])
    attachments = issue.get("fields", {}).get("attachment", [])
    return {a["filename"]: a["id"] for a in attachments}


def _scan_branch_epics(artifacts_dir, strat_id):
    """Find conditional branch epic files for a strategy.

    Returns dict mapping (branch_letter, gating_epic_id) to a list of
    (path, frontmatter_dict, body_string) tuples, sorted by epic_id.
    """
    pattern = os.path.join(artifacts_dir, "epic-tasks",
                           f"{strat_id}-BRANCH-*-E*.md")
    paths = sorted(glob.glob(pattern))
    branches = {}
    for path in paths:
        try:
            data, body = read_frontmatter_validated(path, "epic-task")
        except ValidationError as e:
            print(f"  WARNING: Skipping {path}: {e}", file=sys.stderr)
            continue
        branch = data.get("branch")
        gated_by = data.get("gated_by")
        if not branch or not gated_by:
            print(f"  WARNING: Branch file {path} missing branch or "
                  f"gated_by field", file=sys.stderr)
            continue
        key = (branch, gated_by)
        branches.setdefault(key, []).append((path, data, body))
    return branches


def _build_branch_plan_md(branch_epics):
    """Combine branch epic files into a single markdown document.

    Each epic appears as a section with its full frontmatter and body,
    separated by a horizontal rule.
    """
    sections = []
    for path, data, body in branch_epics:
        yaml_str = yaml.dump(
            data, default_flow_style=False, sort_keys=False,
            allow_unicode=True)
        sections.append(f"---\n{yaml_str}---\n{body}")
    return "\n\n---\n\n".join(sections)


def _attach_branch_plans(server, user, token, artifacts_dir, strat_id,
                         id_to_jira_key):
    """Attach conditional branch plans to their gating Investigation epics.

    Each branch becomes a single markdown file attached to the Investigation
    epic that gates it.  Returns error count.
    """
    branches = _scan_branch_epics(artifacts_dir, strat_id)
    if not branches:
        return 0

    errors = 0
    for (branch, gating_epic_id), epics in sorted(branches.items()):
        jira_key = id_to_jira_key.get(gating_epic_id)
        if not jira_key:
            print(f"  WARNING: Cannot attach branch {branch} plan — "
                  f"gating epic {gating_epic_id} not in Jira",
                  file=sys.stderr)
            continue
        try:
            filename = f"{jira_key}-branch-{branch.lower()}-plan.md"
            existing = _get_existing_attachments(
                server, user, token, jira_key)
            content = _build_branch_plan_md(epics)
            action = _replace_attachment(
                server, user, token, jira_key, filename,
                content, existing)
            print(f"  {action.title()} {filename} on {jira_key} "
                  f"({len(epics)} conditional epics)")
        except Exception as e:
            print(f"  ERROR attaching branch {branch} plan to "
                  f"{jira_key}: {e}", file=sys.stderr)
            errors += 1
    return errors


def _replace_attachment(server, user, token, jira_key, filename, content,
                        existing):
    """Upload an attachment, replacing any prior version.

    existing is a {filename: attachment_id} dict from
    _get_existing_attachments.  Returns "attached" | "replaced" | "skipped"
    to indicate what happened (skipped only on empty content).
    """
    if filename in existing:
        delete_attachment(server, user, token, existing[filename])
    add_attachment(server, user, token, jira_key, filename, content)
    return "replaced" if filename in existing else "attached"


def _attach_frontmatter(server, user, token, plan, id_to_jira_key):
    """Attach epic frontmatter YAML to each Jira epic.

    Preserves structured metadata (gate relationships, AI signals, etc.)
    that isn't captured by Jira fields, links, or labels.
    Replaces existing attachment if present (handles re-decomposition).
    Returns error count.
    """
    errors = 0
    for entry in plan:
        epic_id = entry["epic_id"]
        jira_key = id_to_jira_key.get(epic_id)
        if not jira_key:
            continue

        try:
            data, _ = read_frontmatter(entry["path"])
            if not data:
                continue
            filename = f"{jira_key}-frontmatter.yaml"
            existing = _get_existing_attachments(
                server, user, token, jira_key)
            yaml_content = yaml.dump(
                data, default_flow_style=False, sort_keys=False,
                allow_unicode=True)
            action = _replace_attachment(
                server, user, token, jira_key, filename,
                yaml_content, existing)
            print(f"  {action.title()} {filename} on {jira_key}")
        except Exception as e:
            print(f"  ERROR attaching frontmatter to {jira_key}: {e}",
                  file=sys.stderr)
            errors += 1
    return errors


# ─── Repository mode (ADR-0176) ──────────────────────────────────────────────

def _check_destination_creatable(server, user, token, project, issue_type):
    """Fail before any write unless `issue_type` is creatable in `project`.

    Create permission implies browse, so this also establishes that the
    duplicate guard could have seen existing children there. Without it a
    project the token cannot read looks empty, and
    jira_utils.has_existing_epics reports "no children" for a strategy that
    has some — then the strategy is re-decomposed and resubmitted
    (fullsend ADR 0181).
    """
    for entry in _createmeta_entries(server, user, token,
                                     f"/issue/createmeta/{project}/issuetypes"):
        if entry.get("name") == issue_type:
            return
    raise JiraReadError(
        f"{issue_type} is not creatable in {project}, so this run cannot "
        f"place its epics there or see any it created before.")


def _createmeta_entries(server, user, token, path):
    """Yield collection entries from a paginated createmeta endpoint."""
    start = 0
    pages = 0
    while True:
        # Retry like every other Jira read: a transient 429/503 during
        # the pre-write check must not fail the submission.
        page = api_call_with_retry(
            server, f"{path}?startAt={start}&maxResults=100", user, token)
        if not isinstance(page, dict):
            raise JiraReadError(
                f"Jira metadata for {path} returned "
                f"{type(page).__name__} instead of an object.")
        entries = next((page[k] for k in ("issueTypes", "fields", "values")
                        if k in page), [])
        if not isinstance(entries, list):
            raise JiraReadError(
                f"Jira metadata for {path} returned a malformed collection.")
        yield from entries
        total = page.get("total")
        start += len(entries)
        if not entries or page.get("isLast") or \
                (total is not None and start >= total):
            return
        # A deployment whose pages never signal an end (no isLast, no
        # total) must not loop forever.
        pages += 1
        if pages > 50:
            raise JiraReadError(
                f"Jira metadata for {path} did not paginate to an end "
                f"after {pages} pages.")


def _check_repository_field(server, user, token, field_id, project=None):
    """Fail before any write unless field_id is a URL field on the Epic
    create screen of `project`. Raises JiraReadError.

    `project` is passed per destination (ADR 0181): with a per-epic
    destination there is no single target project to infer, and a field on
    one project's screen says nothing about another's.
    """
    epic = None
    if project is None:
        project = _from_workload(("submission", "project"), TARGET_PROJECT)
    issue_type = _from_workload(("submission", "issue_type"),
                                TARGET_ISSUE_TYPE)
    for entry in _createmeta_entries(
            server, user, token, f"/issue/createmeta/{project}/issuetypes"):
        if entry.get("name") == issue_type:
            epic = entry
            break
    if not epic:
        raise JiraReadError(f"{issue_type} is not creatable in "
                            f"{project}.")
    for field in _createmeta_entries(
            server, user, token,
            f"/issue/createmeta/{project}/issuetypes/{epic['id']}"):
        if field.get("fieldId") == field_id:
            custom = (field.get("schema") or {}).get("custom", "")
            if not custom.endswith(":url"):
                raise JiraReadError(
                    f"Repository field {field_id} is not a URL field.")
            return
    raise JiraReadError(f"Repository field {field_id} is not on the "
                        f"{project} {issue_type} create screen.")


def _attach_repositories(strat_id, epics, plan, artifacts_dir="artifacts"):
    """Check every epic's repository and attach what to publish to the plan.

    Returns an error string (nothing may be written) or None. Epics are
    validated from the directory they were scanned from, so a custom
    --artifacts-dir is checked consistently with what is submitted.
    """
    from repository_resolution import (ResolutionError, SourceError,
                                       check_epics, publication)
    import repository_resolution
    try:
        problems = check_epics(
            strat_id, epic_dir=os.path.join(artifacts_dir, "epic-tasks"),
            artifacts_dir=artifacts_dir)
        if problems:
            return "; ".join(problems)
        by_path = {path: data for path, data, _ in epics}
        # One manifest read and one config read for every epic in the
        # strategy, not one per epic.
        manifest_root = repository_resolution.read_manifest(
            repository_resolution.MANIFEST_PATH)
        field_id = repository_resolution._jira_field_id()
        for entry in plan:
            entry["repository"] = publication(by_path[entry["path"]],
                                              manifest_root=manifest_root,
                                              artifacts_dir=artifacts_dir,
                                              field_id=field_id)
    except (ResolutionError, SourceError, ValueError) as e:
        # These are this pipeline's own controlled failures (bad config,
        # unreadable result); their text is authored here and actionable,
        # so it is reported in full rather than reduced to a class name.
        return f"repository check failed: {e}"
    except Exception as e:
        return f"repository check failed: {safe_error_message(e)}"
    return None


def _set_repository_url(server, user, token, issue_key, field_id, url):
    """Set (or clear, url=None) the repository URL field on an existing epic.

    Idempotent PUT, so a transient failure is safe to retry.
    """
    api_call_with_retry(server, f"/issue/{issue_key}", user, token,
                        body={"fields": {field_id: url}}, method="PUT")


def _publish_repository_info(server, user, token, plan, id_to_jira_key):
    """Attach evidence to resolved epics; warn on unresolved ones.

    Idempotent: the evidence attachment is replaced, and the warning comment
    is only added when no earlier one is present. Epics that already existed
    before this run (jira_key in their frontmatter) also get their URL field
    re-synced — a retry after a changed resolution must not leave the old
    URL beside the new evidence, nor any URL beside an unresolved warning.
    Returns error count.
    """
    from repository_resolution import COMMENT_MARKER
    errors = 0
    for entry in plan:
        repo = entry.get("repository")
        jira_key = id_to_jira_key.get(entry["epic_id"])
        if not repo or not jira_key:
            continue
        try:
            if entry["jira_key"]:
                # Pre-existing epic: created with the previous resolution's
                # URL (or none). Freshly created epics already carry the
                # current value, so they are left alone.
                _set_repository_url(server, user, token, jira_key,
                                    repo["field_id"],
                                    repo["url"] if repo["status"] ==
                                    "resolved" else None)
                if repo["status"] == "resolved":
                    # It may also still carry the unresolved warning comment
                    # from the previous run; it is stale now that a
                    # repository is published, so it goes. (Only pre-existing
                    # epics can have one — a fresh epic has no history.)
                    comments = get_comments(server, user, token, jira_key)
                    stale = next((c.get("id") for c in comments
                                  if COMMENT_MARKER in adf_to_markdown(
                                      c.get("body") or {})), None)
                    if stale is not None:
                        delete_comment(server, user, token, jira_key, stale)
                        print(f"  Removed stale unresolved-repository warning "
                              f"on {jira_key}")
            if repo["status"] == "resolved":
                filename = f"{jira_key}-repository-evidence.md"
                existing = _get_existing_attachments(server, user, token, jira_key)
                action = _replace_attachment(server, user, token, jira_key,
                                             filename, repo["evidence_md"],
                                             existing)
                print(f"  {action.title()} {filename} on {jira_key}")
            else:
                if entry["jira_key"]:
                    # Symmetric cleanup: an epic that was resolved last run
                    # may still carry its evidence attachment; next to a
                    # no-repository warning it is contradictory, so it goes.
                    filename = f"{jira_key}-repository-evidence.md"
                    existing = _get_existing_attachments(server, user, token,
                                                         jira_key)
                    if filename in existing:
                        delete_attachment(server, user, token,
                                          existing[filename])
                        print(f"  Removed stale {filename} on {jira_key}")
                # Only a pre-existing epic can already carry the warning —
                # a fresh one gets its comment without the lookup round trip.
                if entry["jira_key"]:
                    comments = get_comments(server, user, token, jira_key)
                    if any(COMMENT_MARKER in adf_to_markdown(c.get("body") or {})
                           for c in comments):
                        print(f"  SKIP warning comment on {jira_key} (present)")
                        continue
                add_comment(server, user, token, jira_key,
                            markdown_to_adf(repo["comment_md"]))
                print(f"  Added unresolved-repository warning on {jira_key}")
        except Exception as e:
            print(f"  ERROR publishing repository info on {jira_key}: {e}",
                  file=sys.stderr)
            errors += 1
    return errors


def _current_workload():
    """The run's selected workload descriptor, or None (legacy flow).

    Fail-closed (ADR 0166): a workload that is requested but cannot be
    resolved stops the run — delegates to workload.current_workload.
    Kept as a seam so tests can patch workload resolution at the call
    site; current_workload is imported at call time for the same
    reason artifact loading defers its import in fetch_strategy.
    """
    from workload import current_workload
    return current_workload()


def _recheck_live_source(server, user, token, strat_id, workload,
                         artifacts_dir="artifacts"):
    """Recheck live source approval and content freshness (ADR 0166).

    Returns None when the source is still approved and unchanged since
    fetch, or a string describing the problem.
    """
    # Fields the fetch read, plus components when repository mode may
    # have recorded them: the fingerprint digests exactly these.
    from fetch_strategy import (_jira_fields, content_fingerprint,
                                 resolve_source_body)
    from repository_resolution import repository_mode
    try:
        live = get_issue(server, user, token, strat_id,
                         fields=_jira_fields())
    except Exception as e:
        # Transport/credential failures are ERRORS, not skips (qodo
        # #12): a batch that submitted nothing must exit nonzero when
        # the reason is that Jira could not be read, so callers know to
        # retry instead of reading "0 submitted, 0 errors" as success.
        raise JiraReadError(
            f"cannot read {strat_id}: {safe_error_message(e)}")
    live_labels = set((live.get("fields") or {}).get("labels") or [])
    missing = [label for label in
               (workload.get("source") or {}).get("ready_labels") or []
               if label not in live_labels]
    if missing:
        return (f"{strat_id} no longer carries approval labels: "
                f"{', '.join(missing)}")
    # Content freshness (ADR 0166, strat-creator S1 pattern): recompute
    # the fingerprint from the live issue with the same body resolver
    # fetch used and compare with the recorded one. Our own label is
    # excluded from the digest, so the label this run is about to add
    # cannot mask a human edit — qodo #13's window does not exist here.
    strat_path = os.path.join(artifacts_dir, "strat-tasks",
                              f"{strat_id}.md")
    try:
        source_fm, _ = read_frontmatter(strat_path)
    except Exception:
        source_fm = None
    recorded = (source_fm or {}).get("source_fingerprint") or ""
    if not recorded:
        return (f"{strat_id}: no source_fingerprint under a bound "
                f"workload ({workload.get('id')}); re-fetch and re-plan")
    # The fingerprint's components payload exists only in repository
    # mode, so a fetch/submit flag mismatch would read as a content
    # change. Say what actually happened (jctanner E8) — the artifacts
    # record the flag the fetch ran with.
    recorded_repo_mode = (source_fm or {}).get("source_repository_mode")
    if recorded_repo_mode is not None and \
            bool(recorded_repo_mode) != repository_mode():
        return (f"{strat_id}: repository mode differs between fetch "
                f"({bool(recorded_repo_mode)}) and submit "
                f"({repository_mode()}) — the components payload is "
                f"part of the fingerprint; re-run submit with "
                f"EPIC_CREATOR_REPOSITORY_MODE matching fetch")
    body, _ = resolve_source_body(live, workload,
                                  server=server, user=user, token=token)
    components = None
    if repository_mode():
        # Same derivation and order as _write_strategy, or the digests
        # would differ on identical content.
        components = [c.get("name") for c in
                      (live.get("fields") or {}).get("components") or []
                      if isinstance(c, dict)]
    if content_fingerprint(live.get("fields") or {}, body, components,
                           workload) != recorded:
        return (f"{strat_id}: content changed since fetch "
                f"(fingerprint mismatch); re-fetch and re-plan")
    return None


def _verify_binding(artifacts_dir="artifacts"):
    """A bound run submits under the rules it was planned with (ADR 0166):
    re-check the state's binding digests before any Jira write. An
    existing but unreadable state file fails closed — including for a
    legacy (no-workload) invocation sharing the workspace: a corrupt
    state may be a bound run in trouble, and submitting past it blind
    is worse than stopping to look."""
    state_file = "tmp/pipeline-state.yaml"
    if not os.path.exists(state_file):
        return
    try:
        with open(state_file) as f:
            state = yaml.safe_load(f) or {}
    except Exception as e:
        raise SystemExit(
            f"submit: cannot read pipeline state {state_file}: {e}")
    if not isinstance(state, dict):
        raise SystemExit(
            f"submit: pipeline state {state_file} is not a mapping — "
            f"refusing to submit without verifying the workload binding")
    if not state.get("workload_id"):
        return
    from pipeline_state import check_binding
    if not check_binding(
            state, artifacts_dir=artifacts_dir):
        raise SystemExit(
            "binding changed — submission refused; re-fetch and re-plan")


def _from_workload(path, legacy):
    """Resolve a value from the bound workload descriptor (ADR 0166).

    path is a tuple of nested keys into the descriptor; the legacy
    constant is the fallback, so a run without a bound workload keeps
    today's exact behavior (flow guarantee).
    """
    node = _current_workload() or {}
    for key in path:
        if not isinstance(node, dict):
            node = None
            break
        node = node.get(key)
    return node if node is not None else legacy


def _enforce_review_gate(review_data, workload):
    """ADR 0166 review gate: only plans that clear the workload's
    configured thresholds reach Jira; a failing review routes to revise.

    Returns None when the plan may be submitted, or a string describing
    the failed check. Enforced from the artifact: the aggregate score
    against the descriptor's pass_score, the recommendation, and a
    consistent pass flag (the reviewer's zero_fails ruling is folded
    into that flag by the review policy). A run without a bound
    workload keeps today's behavior — the review's own pass boolean
    decides.
    """
    if not workload:
        return None
    gate = workload.get("_scoring") or {}
    # Default 10, matching review routing: a missing or misspelled
    # pass_score must not loosen the gate.
    pass_score = gate.get("pass_score", 10)
    score = review_data.get("score")
    if not isinstance(score, int) or score < pass_score:
        return f"score {score!r} is below the workload's pass_score {pass_score}"
    if review_data.get("recommendation") != "accept":
        return (f"recommendation {review_data.get('recommendation')!r} "
                f"is not accept")
    if review_data.get("pass") is not True:
        return "review is not marked pass"
    return None

def _submit_strategy(server, user, token, strat_id, plan, dry_run,
                     artifacts_dir="artifacts", repo_mode=False,
                     checked_fields=None):
    """Execute all submission phases for one strategy.

    Returns (created_count, error_count).
    """
    if not repo_mode and any(e.get("repository_resolution") for e in plan):
        # Not an error — flag-off is a legitimate configuration — but never
        # silent: these epics were resolved in a repository-mode run, and
        # submitting them without the flag publishes no URL, no evidence,
        # and no unresolved warning.
        print(f"  WARNING: {strat_id}: epics carry repository assignments, "
              f"but EPIC_CREATOR_REPOSITORY_MODE is off — no repository "
              f"URL, evidence, or unresolved warning will be published",
              file=sys.stderr)
    if dry_run:
        already = [e for e in plan if e["jira_key"]]
        pending = [e for e in plan if not e["jira_key"]]
        if already:
            print("  [DRY RUN] Already created:")
            for entry in already:
                print(f"    - {entry['jira_key']} <- {entry['epic_id']}")
        print("  [DRY RUN] Would create:")
        for entry in pending:
            print(f"    - {entry['epic_id']}: {entry['title'][:60]}")
            repo = entry.get("repository")
            if repo:
                target = repo["url"] if repo["status"] == "resolved" else \
                    "unresolved (empty field + warning comment)"
                print(f"        repository: {target}")
        print("  [DRY RUN] Would attach frontmatter to each epic")
        print(f"  [DRY RUN] Would label {strat_id} with "
              f"{_from_workload(('source', 'processed_label'), STRAT_LABEL)}")
        return len(pending), 0

    failure = None
    recovery = (
        "Check Jira credentials and access, then retry the same submission with "
        "its checks enabled. Preserve the original artifacts and recorded "
        "jira_key values for partial resumes.")
    try:
        verify_jira_auth(server, user, token)
        # A fresh breakdown must still be eligible at the actual write boundary.
        # Recorded keys identify partial submissions that this script can resume.
        if not any(entry["jira_key"] for entry in plan):
            strategy = get_issue(server, user, token, strat_id,
                                 fields=["issuelinks"])
            if not isinstance(strategy, dict) or strategy.get("key") != strat_id:
                raise JiraReadError("Jira did not return the requested strategy.")
            if has_existing_epics(strategy, server, user, token):
                failure = "Strategy already has linked epics."
                recovery = (
                    "Review the existing epics instead of submitting a fresh "
                    "breakdown. To resume a partial submission, use its original "
                    "artifacts with the recorded jira_key values.")
        repo_fields = {e["repository"]["field_id"] for e in plan
                       if e.get("repository")}
        if not failure:
            # One create-screen check per (field, destination) per run.
            # With a per-epic destination (ADR 0181) a field verified on one
            # project's screen says nothing about another's, so every
            # project this plan will write to is checked before the first
            # create.
            checked = checked_fields if checked_fields is not None else set()
            declared = _from_workload(("submission", "project"),
                                      TARGET_PROJECT)
            issue_type = _from_workload(("submission", "issue_type"),
                                        TARGET_ISSUE_TYPE)
            if submission_project.is_lookup(declared):
                # Components are per project; the decomposer chose from the
                # source's list (ADR 0181). Re-check before the first write.
                _apply_destination_components(server, user, token, plan)
            for project in _plan_destinations(plan):
                # Under a lookup the epics go somewhere the workload does
                # not name, so establish the run can create there at all —
                # and therefore could have seen existing children there —
                # before the first write.
                if (submission_project.is_lookup(declared)
                        and ("creatable", project) not in checked):
                    _check_destination_creatable(server, user, token,
                                                 project, issue_type)
                    checked.add(("creatable", project))
                for field_id in repo_fields:
                    if (field_id, project) in checked:
                        continue
                    _check_repository_field(server, user, token, field_id,
                                            project=project)
                    checked.add((field_id, project))
    except (JiraReadError, OSError, ValueError, http.client.HTTPException) as e:
        failure = safe_error_message(e)
    if failure:
        print(f"  ERROR: Submission blocked for {strat_id}: {failure}", file=sys.stderr)
        print(f"  No Jira writes were made for {strat_id} in this attempt.\n"
              f"  Report the failure. {recovery}", file=sys.stderr)
        return 0, 1

    # Fetch strategy assignee to propagate to epics
    assignee_id = _get_strat_assignee(server, user, token, strat_id)

    # Phase 1: Create epic issues as children of strategy (idempotent)
    print("  Phase 1: Creating epics...")
    id_to_jira_key, errors = _create_epics(server, user, token, plan,
                                           strat_id, assignee_id,
                                           artifacts_dir=artifacts_dir)
    created = len(id_to_jira_key) - sum(
        1 for e in plan if e["jira_key"])

    if not id_to_jira_key:
        print("  No epics created — skipping linking and labeling")
        return 0, errors

    # Phase 2: Create dependency links (for all created epics, including
    # those from prior runs — links are idempotent)
    print("  Phase 2: Creating dependency links...")
    errors += _create_dependency_links(
        server, user, token, plan, id_to_jira_key)

    # Phase 3: Attach frontmatter YAML to each epic
    print("  Phase 3: Attaching frontmatter metadata...")
    errors += _attach_frontmatter(
        server, user, token, plan, id_to_jira_key)

    # Phase 3b: Repository evidence / unresolved warnings (repository mode)
    if any(e.get("repository") for e in plan):
        print("  Phase 3b: Publishing repository evidence...")
        errors += _publish_repository_info(
            server, user, token, plan, id_to_jira_key)

    # Phase 4: Attach conditional branch plans to investigation epics
    print("  Phase 4: Attaching branch plans...")
    errors += _attach_branch_plans(
        server, user, token, artifacts_dir, strat_id, id_to_jira_key)

    # Phase 5: Label source strategy (only when ALL epics are created AND no link/attachment failures)
    # E3: processed label must count link and attachment failures (not just keys)
    all_created = len(id_to_jira_key) == len(plan) and errors == 0
    if all_created:
        print("  Phase 5: Labeling source strategy...")
        if not _label_strategy(server, user, token, strat_id,
                               artifacts_dir):
            errors += 1
    else:
        if len(id_to_jira_key) != len(plan):
            print(f"  Phase 5: SKIP labeling — "
                  f"{len(plan) - len(id_to_jira_key)} epics not yet created")
        else:
            print(f"  Phase 5: SKIP labeling — {errors} link/attachment failures")

    return created, errors


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("strat_ids", nargs="*", metavar="RHAISTRAT-ID",
                        help="Strategy IDs to submit epics for")
    parser.add_argument("--all", action="store_true",
                        help="Submit all strategies with passing reviews")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print planned actions without making API calls")
    parser.add_argument("--artifacts-dir", default="artifacts",
                        help="Artifacts directory (default: artifacts)")
    args = parser.parse_args()

    if not args.strat_ids and not args.all:
        parser.error("Provide RHAISTRAT IDs or use --all")

    # Before any Jira write: a bound run must still be bound to the
    # same workload, policies, and sources it was planned with (ADR 0166).
    _verify_binding(args.artifacts_dir)
    # And its workload must resolve — fail closed, not legacy fallback.
    _current_workload()

    server, user, token = require_env()
    if not args.dry_run and not all([server, user, token]):
        print("Error: JIRA_SERVER, JIRA_USER, and JIRA_TOKEN env vars "
              "required.", file=sys.stderr)
        print("Set these or use --dry-run for local-only validation.",
              file=sys.stderr)
        sys.exit(1)

    # Repository mode (ADR-0176): read the flag before anything else.
    from repository_resolution import FlagError, repository_mode
    try:
        repo_mode = repository_mode()
    except FlagError as e:
        print(f"Error: {e}", file=sys.stderr)
        # Exit 2 = configuration failure, the same contract
        # pipeline_state.py and repository_resolution.py document.
        sys.exit(2)

    # Load canonical component list for validation
    valid_components = _load_valid_components()

    # Determine which strategies to submit
    if args.all:
        epic_tasks_dir = os.path.join(args.artifacts_dir, "epic-tasks")
        if not os.path.isdir(epic_tasks_dir):
            print(f"Error: {epic_tasks_dir} is not a directory.",
                  file=sys.stderr)
            sys.exit(1)
        strat_ids = _find_submittable_strats(args.artifacts_dir)
        if not strat_ids:
            # An empty batch (e.g. every strategy already has epics) is a
            # normal outcome for scheduled runs, not a failure.
            print("No decompositions found. Nothing to submit.")
            return
    else:
        strat_ids = args.strat_ids

    # Per-ticket content failures (jctanner round-3 F2) skip one strategy.
    from fetch_strategy import SourceContentError

    total_created = 0
    total_skipped = 0
    total_errors = 0
    # Repository field checks are identical for every strategy: remember
    # which custom fields have passed the create-screen check this run.
    checked_fields = set()

    for strat_id in strat_ids:
        print(f"\n{'='*60}")
        print(f"Strategy: {strat_id}")
        print(f"{'='*60}")

        # Check review status
        passed, review_data = _check_review_passed(args.artifacts_dir,
                                                   strat_id)
        if not passed:
            print(f"  SKIP: Review did not pass (or not found)")
            total_skipped += 1
            continue
        # Workload identity (ADR 0166): under a bound workload, only
        # strategies fetched under that workload may be submitted — a
        # decomposition from a legacy run or another workload is not
        # ours to publish. E4: refuse stateless submission of workload-tagged
        # plans when state file is missing (legacy fallback would bypass all gates).
        workload = _current_workload()
        # strat_id reaches a JQL clause on the reconcile path; validate
        # it against the bound workload's id_pattern (jctanner E8). A
        # legacy run keeps main's RHAISTRAT-only scope, mirroring
        # _find_submittable_strats.
        id_pattern = (((workload or {}).get("source") or {})
                      .get("id_pattern") or r"RHAISTRAT-\d+")
        if not re.fullmatch(id_pattern, strat_id):
            print(f"  ERROR: {strat_id!r} does not match the "
                  f"id_pattern {id_pattern}; refusing to submit",
                  file=sys.stderr)
            total_errors += 1
            continue
        # Check stateless workload-tagged plan before workload branch
        strat_path = os.path.join(args.artifacts_dir, "strat-tasks",
                                  f"{strat_id}.md")
        try:
            source_fm, _ = read_frontmatter(strat_path)
        except Exception:
            source_fm = None
        fetched_under = (source_fm or {}).get("workload_id")
        if fetched_under and not workload:
            print(f"  ERROR: {strat_id} is workload-tagged ({fetched_under}) "
                  f"but no workload is bound (missing tmp/pipeline-state.yaml) — refusing",
                  file=sys.stderr)
            total_errors += 1
            continue
        if workload:
            if fetched_under != workload["id"]:
                print(f"  SKIP: {strat_id} was fetched under "
                      f"{fetched_under or 'no bound workload'}, not "
                      f"{workload['id']}")
                total_skipped += 1
                continue
            # Run membership (qodo #2): same-workload is not enough —
            # a leftover decomposition from an EARLIER run of this
            # workload was never bound by this run's FETCH, so its
            # source was never verified against this run. Only what
            # the run actually fetched may be published. Stateless
            # A stateless submission (no pipeline state) has no run
            # to be a member of: identity and freshness checks still
            # gate it, membership cannot.
            try:
                with open("tmp/pipeline-state.yaml") as f:
                    run_state = yaml.safe_load(f) or {}
            except Exception:
                run_state = {}
            in_bound_run = (isinstance(run_state, dict)
                            and run_state.get("workload_id")
                            == workload["id"])
            if in_bound_run and strat_id not in (
                    run_state.get("source_digests") or {}):
                print(f"  SKIP: {strat_id} is not part of this bound "
                      "run (not in its fetched sources); re-fetch it "
                      "into a run to submit it")
                total_skipped += 1
                continue
        # Live source recheck (ADR 0166): before any Jira write, the
        # source must still carry its approval labels and must not have
        # changed since fetch. Dry runs are credential-free by design.
        if workload and not args.dry_run:
            try:
                problem = _recheck_live_source(server, user, token,
                                               strat_id, workload,
                                               args.artifacts_dir)
            except JiraReadError as e:
                print(f"  ERROR: Live source recheck: {e}",
                      file=sys.stderr)
                total_errors += 1
                continue
            except SourceContentError as e:
                # Per-ticket content failure (jctanner round-3 F2): one
                # unhealthy source skips this ONE strategy — the batch
                # continues, the error is counted, the operator re-runs.
                print(f"  ERROR: Live source recheck: {e}",
                      file=sys.stderr)
                total_errors += 1
                continue
            if problem:
                print(f"  SKIP: Live source recheck: {problem}")
                total_skipped += 1
                continue
        # Workload review gate (ADR 0166): configured thresholds decide
        # admission to submission; a failing gate routes to revise.
        gate_problem = _enforce_review_gate(review_data, workload)
        if gate_problem:
            print(f"  SKIP: Review gate: {gate_problem}")
            total_skipped += 1
            continue

        # Load epic artifacts
        epics = _scan_epics(args.artifacts_dir, strat_id)
        if not epics:
            print(f"  SKIP: No epic artifacts found")
            total_skipped += 1
            continue

        print(f"  Review: score={review_data.get('score')}, pass=True")
        print(f"  Epics: {len(epics)}")

        # Build submission plan
        plan = _build_plan(epics, valid_components)
        if repo_mode:
            problem = _attach_repositories(strat_id, epics, plan,
                                           args.artifacts_dir)
            if problem:
                print(f"  ERROR: Submission blocked for {strat_id}: {problem}",
                      file=sys.stderr)
                print(f"  No Jira writes were made for {strat_id}.",
                      file=sys.stderr)
                total_errors += 1
                continue
        # The destination follows the resolved repository (ADR 0181), so this
        # runs after resolution. Fails closed before any Jira write.
        try:
            from repository_resolution import SOURCES_DIR
            dests = _assign_projects(plan, snapshot_root=SOURCES_DIR)
        except submission_project.ProjectResolutionError as e:
            print(f"  ERROR: Submission blocked for {strat_id}: {e}",
                  file=sys.stderr)
            print(f"  No Jira writes were made for {strat_id}.",
                  file=sys.stderr)
            total_errors += 1
            continue
        if len(dests) > 1:
            print(f"  Destinations: {', '.join(dests)}")
        _print_plan(plan, strat_id, args.dry_run)

        # Execute submission
        created, errors = _submit_strategy(
            server, user, token, strat_id, plan, args.dry_run,
            artifacts_dir=args.artifacts_dir, repo_mode=repo_mode,
            checked_fields=checked_fields)
        total_created += created
        total_errors += errors

    # ── Summary ──
    print(f"\n{'='*60}")
    print(f"Summary: {total_created} epics created, "
          f"{total_skipped} strategies skipped, "
          f"{total_errors} errors")
    if total_errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
