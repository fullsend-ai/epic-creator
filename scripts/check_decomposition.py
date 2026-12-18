#!/usr/bin/env python3
"""Check one strategy's epic decomposition for structural defects before it is marked complete.

The decompose agent runs this as its final action, with --set-complete (Step 8c
of the decompose policy, workloads/policies/rhai/v1/decompose.md): only when every
check passes does it set decompose_complete=true on the decomposition summary, so
a decomposition with a listed defect is never handed to the review agent. The
revise agent runs it without the flag (Step 3 of the revise policy); it then reads
the epic files, the strategy file and the summary, and writes nothing.
compute_dag_metrics.py (run by the pipeline) owns epic_count and
critical_path_length; check_components.py owns the component-name logic, which
--set-complete also requires to pass.

Checks (each problem names the epic and the fix):
    schema       every epic file's frontmatter passes the epic-task schema (the
                 validation `frontmatter.py read` applies).
    identity     a main-plan epic's `epic_id` equals its file name and every
                 epic's `parent_strat` is the strategy (submit.py keys Jira issues
                 and links by `epic_id`); a present `dependencies` is a list
                 (not `null`), and every entry is a non-empty epic id string
                 with no surrounding whitespace.
    DAG          no dependency cycle among the epic files, branches included; no
                 dependency on an epic that has no file; no main-plan epic
                 depending on a branch epic.
    branches     every branch epic sets `branch`, matching the outcome letter in
                 its file name, and `gated_by`, which names a main-plan
                 Investigation that is one of its dependencies.
    Rule 19      when the strategy text contains a SAFETY_KEYWORDS term, the main
                 plan has at least two Investigation epics and an Implementation
                 epic whose dependencies include at least two distinct ones.
                 --rule19-confirmed skips this check; so does a summary with
                 `triage` set (Step 0 stops before the generation rules).
    Rule 6       every main-plan general implementation (type Implementation, no
                 implementation_type) of a component that has a main-plan
                 repo-onboarding epic lists that repo-onboarding epic in its
                 dependencies.
    Staff input  no main-plan Implementation epic carries a component that the
                 strategy's Staff Engineer Input section (a heading such as
                 `Staff Engineer Input` or `Staff Engineer / SME Input`) rules out
                 changing: a canonical component name next to an
                 SME_EXCLUSION_PATTERNS phrase in one clause (compared
                 case-insensitively). Investigation epics may carry it.
                 --sme-scope-confirmed skips this check; it is also skipped when
                 the canonical component list is missing.
The canonical component list is the one check_components.py reads: the bound
workload's planning.components.file, else .context/rhai-components.txt.
A main-plan Investigation that no epic depends on is reported as a warning.
With --set-complete two more conditions must hold: the decomposition summary
exists (with this strategy as its `parent_strat`), and check_components.py
reports no INVALID, CONFLICT or BAD FLAG epic (skipped, as there, when the
canonical component list is missing).

The Rule 19 and Staff Engineer Input checks match keywords in free text, so they
can fire on a strategy they do not apply to, or miss one they do. The two
override flags are for the first case; the review agent is the backstop for the
second.

Usage:
    python3 scripts/check_decomposition.py RHAISTRAT-1234 [--rule19-confirmed] [--sme-scope-confirmed] [--set-complete]

Exit codes:
    0  every check passed (warnings may be printed); with --set-complete,
       decompose_complete=true has been written to the summary
    1  at least one problem found, or decompose_complete could not be written;
       nothing was written — fix each listed problem and re-run
    2  usage error
"""

import argparse
import os
import re
import sys

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import (SCHEMAS, ValidationError, read_frontmatter, read_frontmatter_validated,
                            update_frontmatter)
import check_components
from check_components import load_components
from compute_dag_metrics import EPIC_DIR, find_epics

STRAT_DIR = "artifacts/strat-tasks"

# Step 0 triage values: a triaged plan stops before the generation rules (Rule 19 included).
TRIAGE_VALUES = tuple(SCHEMAS["decomp-summary"]["triage"]["enum"])

# The outcome letter in a branch file name ({ID}-BRANCH-<X>-ENNN), as find_epics matches it.
BRANCH_LETTER = re.compile(r"-BRANCH-([A-Z])-E\d{3}$")

# check_components.py statuses that block --set-complete (valid and FLAGGED do not).
COMPONENT_BLOCKING = (check_components.STATUS_INVALID, check_components.STATUS_CONFLICT,
                      check_components.STATUS_BAD_FLAG)

# A strategy whose text contains any of these (case-insensitive substrings) is
# treated as safety-critical for Rule 19.
SAFETY_KEYWORDS = (
    "rbac",
    "role-based access",
    "role based access",
    "authoriz",       # authorization / authorize / unauthorized
    "authz",
    "guardrail",
    "sandbox",
    "isolat",         # isolation / isolating / isolate
    "least privilege",
    "permission model",
)

# Phrases that, in a Staff Engineer Input sentence, signal that a component is
# excluded from changes. Matched case-insensitively against single sentences.
SME_EXCLUSION_PATTERNS = (
    r"rul\w* out",
    r"out of scope",
    r"no changes? to",
    r"not (?:be )?chang",
    r"without chang",
    r"must not (?:be )?(?:chang|modif|patch|touch|alter)",
    r"should not (?:be )?(?:chang|modif|patch|touch|alter)",
    r"no modification",
    r"avoid (?:chang|patch|modif|touch)",
    r"exclud\w* from (?:the )?scope",
    r"will not (?:be )?(?:chang|modif|patch|touch|alter)",
    r"off[- ]limits",
    r"not (?:be )?(?:modified|patched|touched|altered)",
)

# A clause matching one of these says the opposite of an exclusion; it is skipped.
SME_NEGATION_PATTERNS = (
    r"not rul\w* out",
    r"do(?:es)?n'?t rul\w* out",
    r"not exclude",
    r"not out of scope",
)

# Sentences end at . ! ? followed by whitespace, or at a line break. Clauses end at
# these too: "rule out A; changes go to B" and "A is ruled out, but B ..." are two
# clauses, and the phrase in the first says nothing about B.
SME_SENTENCE_SPLIT = r"(?:\n+|(?<=[.!?])\s+)"
SME_CLAUSE_SPLIT = r";|\bbut\b|\binstead\b|\bwhereas\b"

# Within one clause, a component name counts as excluded when it starts at most this
# many characters after the end of an exclusion phrase, or ends at most this many
# before its start.
SME_WINDOW_AFTER = 40
SME_WINDOW_BEFORE = 60

# A fenced code block's opening or closing line (``` or ~~~, indented at most 3 spaces).
FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def dependencies(fm):
    """The epic's dependency ids: the string entries of its `dependencies` list."""
    deps = fm.get("dependencies")
    if not isinstance(deps, list):
        return []
    return [d.strip() for d in deps if isinstance(d, str) and d.strip()]


def dependency_entry_problems(eid, fm):
    """One message per `dependencies` entry that is not an unpadded, non-empty id string.

    submit.py uses the entries verbatim (plan display, Blocks links), so a number
    or a padded id that dependencies() would drop or strip still breaks submission.
    A `dependencies` value that is present but not a list (`null` included, which
    the schema accepts for the optional field) is one problem: submit.py iterates it
    when it creates the Blocks links, after the Jira issues already exist. The
    suggested fix quotes 'dependencies=[]': unquoted, zsh reads it as a glob and
    aborts with "no matches found" before frontmatter.py runs.
    """
    if "dependencies" not in fm:
        return []
    deps = fm["dependencies"]
    if not isinstance(deps, list):
        return [f"{eid} has dependencies={deps!r}: `dependencies` must be a list (Jira submission "
                "iterates it). Fix with: python3 scripts/frontmatter.py set <epic file> "
                "'dependencies=[]' (or dependencies=<id>,<id>)"]
    return [f"{eid} has dependencies entry {d!r}: every entry must be an epic id string with no "
            "surrounding whitespace (Jira submission uses the entries verbatim). Fix with: "
            "python3 scripts/frontmatter.py set <epic file> dependencies=<id>,<id>"
            for d in deps if not isinstance(d, str) or not d.strip() or d != d.strip()]


def find_cycle(nodes, edges):
    """Return one dependency cycle as a list of ids (first id repeated at the end), or None.

    Only edges between members of ``nodes`` are followed.
    """
    white, gray, black = 0, 1, 2
    color = {n: white for n in nodes}
    stack = []

    def visit(n):
        color[n] = gray
        stack.append(n)
        for d in edges.get(n, []):
            if d not in color:
                continue
            if color[d] == gray:
                return stack[stack.index(d):] + [d]
            if color[d] == white:
                cycle = visit(d)
                if cycle:
                    return cycle
        stack.pop()
        color[n] = black
        return None

    for n in sorted(nodes):
        if color[n] == white:
            cycle = visit(n)
            if cycle:
                return cycle
    return None


def is_safety_critical(strategy_text):
    """True if the strategy text contains any SAFETY_KEYWORDS term."""
    lowered = (strategy_text or "").lower()
    return any(k in lowered for k in SAFETY_KEYWORDS)


def rule19_status(epics):
    """Rule 19 wiring over ``epics`` (main-plan epic id -> frontmatter).

    Returns (ok, detail). ok requires at least two Investigation epics and at
    least one Implementation epic whose dependencies include two or more distinct ones.
    """
    inv_ids = [eid for eid, fm in epics.items() if fm.get("type") == "Investigation"]
    gated_impls = []
    for eid, fm in epics.items():
        if fm.get("type") != "Implementation":
            continue
        inv_deps = {d for d in dependencies(fm) if d in inv_ids}  # distinct: a repeated id counts once
        if len(inv_deps) >= 2:
            gated_impls.append(eid)
    if len(inv_ids) >= 2 and gated_impls:
        return True, ""
    return False, (f"Investigation epics found: {inv_ids or 'none'}; "
                   f"Implementations gated by >=2 Investigations: {gated_impls or 'none'}")


def _component(fm):
    comp = fm.get("component")
    return comp.strip() if isinstance(comp, str) else ""


def _implementation_type(fm):
    value = fm.get("implementation_type")
    return value.strip() if isinstance(value, str) else ""


def is_general_implementation(fm):
    """A general implementation: type Implementation with no implementation_type."""
    return fm.get("type") == "Implementation" and not _implementation_type(fm)


def rule6_violations(epics, main_ids):
    """Rule 6: repo-onboarding -> general implementation of the SAME component is serial.

    Returns one message per main-plan general implementation that does not
    depend on its component's main-plan repo-onboarding epic.
    """
    problems = []
    repo_onb = {eid: epics[eid] for eid in main_ids
                if epics[eid].get("type") == "Implementation"
                and _implementation_type(epics[eid]) == "repo-onboarding"}
    if not repo_onb:
        return problems
    for eid in sorted(main_ids):
        fm = epics[eid]
        if not is_general_implementation(fm):
            continue
        comp = _component(fm)
        if not comp:
            continue
        for rid in sorted(repo_onb):
            if _component(repo_onb[rid]).lower() != comp.lower():
                continue  # Rule 6 does not block other components
            if rid not in dependencies(fm):
                problems.append(
                    f"{eid} is the general implementation of component '{comp}' but does not "
                    f"depend on repo-onboarding epic {rid} ({_component(repo_onb[rid])}). Rule 6 "
                    "makes the repo-onboarding -> general implementation edge of the SAME "
                    "component always serial (the code needs the repo to exist). Fix: add "
                    f"'{rid}' to {eid}'s dependencies. Do NOT add edges to other components' epics.")
    return problems


def strip_fences(text):
    """``text`` with the lines of its fenced code blocks (``` or ~~~) blanked.

    A fenced line is code, not prose: a `# comment` in it is not a heading, and
    it says nothing about scope. An unclosed fence runs to the end of the text,
    as in CommonMark. Line breaks are kept, so paragraphs stay apart.
    """
    out, fence = [], None
    for line in text.splitlines(keepends=True):
        m = FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
        elif fence is not None and m and m.group(1)[0] == fence[0] \
                and len(m.group(1)) >= len(fence) and not line[m.end():].strip():
            fence = None
        elif fence is None:
            out.append(line)
            continue
        out.append("\n")
    return "".join(out)


def extract_sme_section(text):
    """Return the body of the strategy's Staff Engineer Input section, or ''.

    The section's heading contains "staff engineer" and, later on the same line,
    "input" (case-insensitive), so both `Staff Engineer Input` and strat-creator's
    `Staff Engineer / SME Input` match. The section runs from its heading to the
    next heading of the same or a higher level. Fenced code blocks are ignored:
    their lines neither start nor end the section, and are not part of it.
    """
    if not text:
        return ""
    text = strip_fences(text)
    m = re.search(r"(?im)^#{1,6}[^\n]*staff engineer[^\n]*input[^\n]*$", text)
    if not m:
        return ""
    level = len(m.group(0)) - len(m.group(0).lstrip("#"))
    rest = text[m.end():]
    nxt = re.search(r"(?m)^#{1,%d}[ \t]" % level, rest)
    return rest[:nxt.start()] if nxt else rest


def canonical_mentions(low, canonical):
    """(start, end, name) for each canonical name in ``low`` (lower-cased text).

    A match nested in a longer one is dropped: in "vllm runtime", `vLLM Runtime`
    is named and `vLLM` is not.
    """
    found = [(m.start(), m.end(), comp) for comp in canonical
             for m in re.finditer(r"\b%s\b" % re.escape(comp.lower()), low)]
    return [(s, e, comp) for s, e, comp in found
            if not any(s2 <= s and e <= e2 and (s2, e2) != (s, e) for s2, e2, _ in found)]


def sme_excluded_components(strategy_text, canonical):
    """Canonical components the strategy's Staff Engineer Input rules out changing.

    The section is split into sentences (SME_SENTENCE_SPLIT), and each sentence
    into clauses at `;`, "but", "instead" and "whereas" (SME_CLAUSE_SPLIT). A
    component is excluded when one clause contains an exclusion phrase and names
    the component within the SME_WINDOW_* distance of it. A clause that matches an
    SME_NEGATION_PATTERNS phrase is skipped. So "We rule out changing A; changes go
    to B." and "Changing A is ruled out; use B for the hook." exclude A, not B. A
    name nested in a longer canonical name ("vLLM" in "vLLM Runtime") is not a
    mention of its own.
    """
    section = extract_sme_section(strategy_text)
    if not section:
        return set()
    excluded = set()
    for sentence in re.split(SME_SENTENCE_SPLIT, section):
        for clause in re.split(SME_CLAUSE_SPLIT, sentence.lower()):
            if not clause.strip():
                continue
            if any(re.search(p, clause) for p in SME_NEGATION_PATTERNS):
                continue
            spans = [m.span() for p in SME_EXCLUSION_PATTERNS for m in re.finditer(p, clause)]
            if not spans:
                continue
            for start, end, comp in canonical_mentions(clause, canonical):
                if any(0 <= start - p_end <= SME_WINDOW_AFTER
                       or 0 <= p_start - end <= SME_WINDOW_BEFORE
                       for p_start, p_end in spans):
                    excluded.add(comp)
    return excluded


def no_frontmatter_hint(path):
    """The fix for an epic file with no frontmatter block that can be read.

    That is an empty file, a BOM or text before the opening `---`, or a block that
    is not a YAML mapping. Setting one field then fails on every other required
    field, and a full set on such a file keeps the old head in the body.
    """
    required = [name for name, spec in SCHEMAS["epic-task"].items() if spec.get("required")]
    return ("The file has no readable frontmatter block: it must begin with a `---` line (no BOM "
            "or text before it) and the block must be a YAML mapping. Rewrite the file head: "
            "remove whatever precedes the body (a BOM, stray text, or the broken block), then set "
            f"every required field in one command: python3 scripts/frontmatter.py set {path} "
            + " ".join(f"{name}=<value>" for name in required))


def load_epics(strat_id, epic_dir=EPIC_DIR):
    """Read every epic file of ``strat_id`` through the epic-task schema.

    Returns (epics, branch_ids, problems): epic id -> validated frontmatter, the
    ids of the branch files, and one message per file that could not be read
    or failed the schema.
    """
    epics, branch_ids, problems = {}, set(), []
    for eid, is_branch in find_epics(strat_id, epic_dir).items():
        path = os.path.join(epic_dir, eid + ".md")
        try:
            data, _ = read_frontmatter_validated(path, "epic-task")
        except ValidationError as exc:
            if not read_frontmatter(path)[0]:
                problems.append(f"{exc}\n    {no_frontmatter_hint(path)}")
            else:
                problems.append(f"{exc}\n    Fix each field with: python3 scripts/frontmatter.py "
                                f"set {path} <field>=<value>")
            continue
        except (yaml.YAMLError, OSError, UnicodeDecodeError, ValueError) as exc:
            problems.append(f"{path}: unreadable frontmatter ({type(exc).__name__}: {exc})")
            continue
        epics[eid] = data
        if is_branch:
            branch_ids.add(eid)
    return epics, branch_ids, problems


def summary_path(strat_id, epic_dir=EPIC_DIR):
    return os.path.join(epic_dir, f"{strat_id}-decomposition.md")


def summary_frontmatter(strat_id, epic_dir=EPIC_DIR):
    """The summary's frontmatter, or {} when it is missing or unreadable (mark_complete reports those)."""
    try:
        data, _ = read_frontmatter(summary_path(strat_id, epic_dir))
    except (yaml.YAMLError, OSError, UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def component_problems(strat_id, canonical, epic_dir=EPIC_DIR):
    """check_components.py's blocking verdicts (INVALID, CONFLICT, BAD FLAG) for the strategy.

    Returns one message per blocking epic, in check_components.py's own format
    (with its suggested fix). FLAGGED epics (needs_component: true) do not block.
    """
    try:
        results = check_components.check_strategy(os.path.dirname(epic_dir), strat_id, canonical)
    except (yaml.YAMLError, OSError, UnicodeDecodeError, ValueError) as exc:
        return [f"check_components.py could not read the epic files ({type(exc).__name__}: {exc})"]
    return [check_components.format_result(r) for r in results if r["status"] in COMPONENT_BLOCKING]


def mark_complete(strat_id, epic_dir=EPIC_DIR):
    """Set decompose_complete=true on the summary. Returns None, or the reason it failed."""
    try:
        update_frontmatter(summary_path(strat_id, epic_dir), {"decompose_complete": True},
                           "decomp-summary")
    except ValidationError as exc:
        return f"summary frontmatter invalid, decompose_complete not set: {exc}"
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
        return f"summary could not be written ({type(exc).__name__}: {exc})"
    return None


def check_strategy(strat_id, rule19_confirmed=False, sme_scope_confirmed=False, set_complete=False,
                   epic_dir=EPIC_DIR, strat_dir=STRAT_DIR):
    """Run every check on one strategy.

    With ``set_complete``, also require the decomposition summary to exist and
    check_components.py to report no blocking epic (the conditions for setting
    decompose_complete). Writes nothing. The component list is the one
    load_components() reads with no argument: the bound workload's
    planning.components.file, else .context/rhai-components.txt (the file
    submit.py validates against).

    Returns a dict: ``errors`` and ``warnings`` (lists of messages), ``skipped``
    (checks not run, with the reason), and the ``main_plan`` and ``branch``
    epic counts.
    """
    result = {"errors": [], "warnings": [], "skipped": [], "main_plan": 0, "branch": 0}
    errors, warnings, skipped = result["errors"], result["warnings"], result["skipped"]

    if set_complete and not os.path.exists(summary_path(strat_id, epic_dir)):
        errors.append(f"decomposition summary {summary_path(strat_id, epic_dir)} does not exist — "
                      "write it first (Step 8a); decompose_complete cannot be set without it")
    summary = summary_frontmatter(strat_id, epic_dir)
    if set_complete and summary.get("parent_strat") not in (None, strat_id):
        errors.append(f"decomposition summary has parent_strat={summary.get('parent_strat')!r}, "
                      f"not {strat_id} — fix it with: python3 scripts/frontmatter.py set "
                      f"{summary_path(strat_id, epic_dir)} parent_strat={strat_id}")

    epics, branch_ids, problems = load_epics(strat_id, epic_dir)
    main_ids = set(epics) - branch_ids
    result["main_plan"], result["branch"] = len(main_ids), len(branch_ids)
    if problems:
        errors.extend(problems)
        return result  # the structural checks need every epic's frontmatter
    if not main_ids:
        errors.append(f"no main-plan epic files match {epic_dir}/{strat_id}-ENNN.md")
        return result

    # Identity: submit.py keys Jira issues and Blocks links by the frontmatter epic_id
    for eid in sorted(epics):
        fm = epics[eid]
        if eid in main_ids and fm.get("epic_id") != eid:
            errors.append(f"{eid}.md has epic_id={fm.get('epic_id')!r}; a main-plan epic's epic_id "
                          f"must equal its file name. Fix with: python3 scripts/frontmatter.py set "
                          f"{os.path.join(epic_dir, eid + '.md')} epic_id={eid}")
        if fm.get("parent_strat") != strat_id:
            errors.append(f"{eid} has parent_strat={fm.get('parent_strat')!r}, not {strat_id}")
        errors.extend(dependency_entry_problems(eid, fm))

    # DAG
    edges = {eid: dependencies(fm) for eid, fm in epics.items()}
    for eid in sorted(edges):
        for d in edges[eid]:
            if d not in epics:
                errors.append(f"{eid} depends on '{d}' which has no epic file (dangling dependency)")
            elif d in branch_ids and eid in main_ids:
                errors.append(
                    f"main-plan epic {eid} depends on branch epic {d} — depend on the gating "
                    "Investigation instead (branch epics are not main-plan nodes)")
    cycle = find_cycle(set(epics), edges)
    if cycle:
        errors.append("dependency cycle: " + " -> ".join(cycle))

    # Branch epic frontmatter
    for eid in sorted(branch_ids):
        fm = epics[eid]
        letter = BRANCH_LETTER.search(eid).group(1)
        if not fm.get("branch"):
            errors.append(f"branch epic {eid} is missing 'branch' (the outcome letter)")
        elif fm["branch"] != letter:
            # Exact match: submit.py groups branch plans by the raw `branch` value, so 'a' and
            # 'A' would form two plans with one attachment name, the second replacing the first.
            errors.append(f"branch epic {eid} has branch={fm['branch']!r} but its file name says "
                          f"outcome {letter} — set branch={letter} exactly (one upper-case letter, "
                          "no spaces): Jira submission groups branch plans by the exact `branch` value")
        gate = fm.get("gated_by")
        if not gate:
            errors.append(f"branch epic {eid} is missing 'gated_by'")
        elif gate not in epics:
            errors.append(f"branch epic {eid} gates on nonexistent epic '{gate}'")
        elif gate in branch_ids or epics[gate].get("type") != "Investigation":
            errors.append(f"branch epic {eid} has gated_by={gate}, which is not a main-plan "
                          "Investigation — gated_by must name the main-plan Investigation whose "
                          "outcome selects this branch (the branch plan is attached to its Jira issue)")
        elif gate not in edges[eid]:
            errors.append(f"branch epic {eid} has gated_by={gate} but it is not in its dependencies")

    # Component names (--set-complete only; check_components.py owns the logic and the list)
    canonical = load_components()
    if set_complete:
        if canonical is None:
            skipped.append("component names (canonical component list not found)")
        else:
            errors.extend(component_problems(strat_id, canonical, epic_dir))

    strategy_file = os.path.join(strat_dir, f"{strat_id}.md")
    strategy_text = ""
    if os.path.exists(strategy_file):
        with open(strategy_file, encoding="utf-8", errors="replace") as f:
            strategy_text = f.read()
    else:
        warnings.append(f"strategy file {strategy_file} not found — the Rule 19 and Staff "
                        "Engineer Input checks have no text to read")

    # Rule 19 (safety-critical strategies)
    if rule19_confirmed:
        skipped.append("Rule 19 (--rule19-confirmed)")
    elif summary.get("triage") in TRIAGE_VALUES:
        skipped.append(f"Rule 19 (triage={summary['triage']}: Step 0 stops before the generation rules)")
    elif is_safety_critical(strategy_text):
        ok, detail = rule19_status({eid: epics[eid] for eid in sorted(main_ids)})
        if not ok:
            errors.append(
                "Rule 19: the strategy looks safety-critical (RBAC / guardrails / sandboxing / "
                "authorization / isolation), so the decomposition needs a fail-mode Investigation "
                "AND a security Investigation as SEPARATE epics, both listed in the dependencies "
                f"of the main Implementation epic. Found: {detail}. If you deliberately judged "
                "this strategy NOT safety-critical, re-run with --rule19-confirmed.")

    # Rule 6 (repo-onboarding -> general implementation of the same component)
    errors.extend(rule6_violations(epics, main_ids))

    # Staff Engineer Input component exclusions
    if sme_scope_confirmed:
        skipped.append("Staff Engineer Input exclusions (--sme-scope-confirmed)")
    elif canonical is None:
        skipped.append("Staff Engineer Input exclusions (canonical component list not found)")
    else:
        excluded = {c.lower() for c in sme_excluded_components(strategy_text, sorted(canonical))}
        for eid in sorted(main_ids):
            fm = epics[eid]
            if fm.get("type") != "Implementation":
                continue  # Investigations about an excluded component are fine
            comp = _component(fm)
            if comp and comp.lower() in excluded:  # case-insensitive, as in Rule 6
                errors.append(
                    f"Staff Engineer Input rules out changing component '{comp}', but {eid} is an "
                    "Implementation epic assigned to that component. Staff Engineer Input "
                    "takes precedence: reassign this epic to the component whose code "
                    "actually changes (the mechanism the staff input names, e.g. the "
                    "platform operator / controller surface), and capture the excluded "
                    "component's passivity as acceptance criteria on that epic. Do NOT "
                    f"delete the epic or its HLR coverage. Investigations about '{comp}' may "
                    "keep the component. If you deliberately judged this exclusion not to "
                    "apply here, re-run with --sme-scope-confirmed.")

    # Informational
    depended_on = {d for deps in edges.values() for d in deps}
    for eid in sorted(main_ids):
        if epics[eid].get("type") == "Investigation" and eid not in depended_on:
            warnings.append(
                f"Investigation {eid} has no dependent epics (nothing is gated on its outcome)")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("strat_id", metavar="RHAISTRAT-ID",
                        help="Strategy ID whose decomposition to check")
    parser.add_argument("--rule19-confirmed", action="store_true",
                        help="you deliberately judged the strategy NOT safety-critical: "
                             "skip the Rule 19 investigation check")
    parser.add_argument("--sme-scope-confirmed", action="store_true",
                        help="you deliberately judged a Staff Engineer Input component "
                             "exclusion not to apply: skip the Staff Engineer Input check")
    parser.add_argument("--set-complete", action="store_true",
                        help="final decompose step: set decompose_complete=true on the summary, "
                             "only if every check passes (and the summary exists and "
                             "check_components.py reports no INVALID, CONFLICT or BAD FLAG "
                             "epic; FLAGGED needs_component epics pass)")
    args = parser.parse_args(argv)

    result = check_strategy(args.strat_id, rule19_confirmed=args.rule19_confirmed,
                            sme_scope_confirmed=args.sme_scope_confirmed,
                            set_complete=args.set_complete)
    for w in result["warnings"]:
        print(f"WARNING: {w}")
    for s in result["skipped"]:
        print(f"SKIPPED: {s}")
    if result["errors"]:
        print(f"FAIL: {len(result['errors'])} structural problem(s) found — fix them and re-run:")
        for e in result["errors"]:
            print("  - " + e.replace("\n", "\n    "))
        if args.set_complete:
            print("decompose_complete NOT set — it is set only on a fully passing run.")
        return 1
    print(f"OK: no structural problems found (main-plan epics: {result['main_plan']}, "
          f"branch epics: {result['branch']})")
    if args.set_complete:
        reason = mark_complete(args.strat_id)
        if reason:
            print(f"FAIL: {reason}")
            return 1
        print("OK: decompose_complete=true set — decomposition is final.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
