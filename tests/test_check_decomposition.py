#!/usr/bin/env python3
"""Tests for scripts/check_decomposition.py — structural checks before a decomposition is marked complete."""
import argparse
import os
import re
import shlex
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from artifact_utils import read_frontmatter, write_frontmatter
import check_decomposition
from check_components import load_components
from check_decomposition import (canonical_mentions, check_strategy, dependency_entry_problems,
                                 extract_sme_section, find_cycle, is_safety_critical,
                                 rule6_violations, rule19_status, sme_excluded_components,
                                 strip_fences)
import frontmatter
import workload

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
# ADR 0166 moved the numbered rules from decompose-agent.md into the workload's decompose policy.
DECOMPOSE_POLICY = os.path.join(REPO, "workloads", "policies", "rhai", "v1", "decompose.md")

SID = "RHAISTRAT-9200"
DIR = "artifacts/epic-tasks"
COMPONENTS = ("Dashboard", "KServe", "Platform Operator", "Feature Store")

# The production component list (the real-tier snapshot), and its canonical names that
# contain a shorter canonical name as a whole word ("vLLM" in "vLLM Runtime").
REAL_COMPONENTS = sorted(load_components(os.path.join(REPO, "eval", "shared", "real",
                                                      "rhai-components.txt")))
NESTED_REAL_COMPONENTS = [(short, long) for long in REAL_COMPONENTS for short in REAL_COMPONENTS
                          if short != long
                          and re.search(r"\b%s\b" % re.escape(short.lower()), long.lower())]

PLAIN_STRATEGY = "# Strategy\n\n## Business Need\n\nShow serving metrics on the dashboard.\n"
SAFETY_STRATEGY = "# Strategy\n\n## Business Need\n\nAdd RBAC to the shared model endpoints.\n"
SME_STRATEGY = (
    "# Strategy\n\n## Staff Engineer Input\n\n"
    "Changing the KServe controller is ruled out: scale-to-zero must use KEDA "
    "ScaledObjects managed by the platform.\n\n## Technical Approach\n\nPatch KServe.\n"
)
# strat-creator's heading, which the real-tier strategies use.
SME_SLASH_STRATEGY = SME_STRATEGY.replace("## Staff Engineer Input", "## Staff Engineer / SME Input")


@pytest.fixture
def tmp_dir(tmp_path):
    orig = os.getcwd()
    os.chdir(tmp_path)
    os.makedirs(DIR)
    os.makedirs("artifacts/strat-tasks")
    os.makedirs(".context")
    with open(".context/rhai-components.txt", "w") as f:
        f.write("\n".join(COMPONENTS) + "\n")
    _strategy(PLAIN_STRATEGY)
    yield tmp_path
    os.chdir(orig)


def _strategy(text, sid=SID):
    with open(os.path.join("artifacts/strat-tasks", f"{sid}.md"), "w") as f:
        f.write(text)


def _epic(short, deps=(), type="Implementation", component="Dashboard", sid=SID, **extra):
    """Write an epic file whose frontmatter passes the epic-task schema."""
    eid = f"{sid}-{short}"
    data = {"epic_id": eid, "title": f"Epic {short}", "parent_strat": sid,
            "component": component, "team": "Team A", "type": type, "priority": "P0",
            "dependencies": [f"{sid}-{d}" for d in deps], **extra}
    path = os.path.join(DIR, eid + ".md")
    write_frontmatter(path, data, "epic-task")
    with open(path, "a") as f:
        f.write(f"# {eid}\n")
    return path


def _summary(sid=SID, **extra):
    path = os.path.join(DIR, f"{sid}-decomposition.md")
    write_frontmatter(path, {"parent_strat": sid, "epic_count": 1, "critical_path_length": 1, **extra},
                      "decomp-summary")
    with open(path, "a") as f:
        f.write("## Epic List\n\nE001\n")
    return path


def _snapshot():
    """Bytes and mtime of every file under the working directory."""
    out = {}
    for root, _, files in os.walk("."):
        for name in files:
            path = os.path.join(root, name)
            with open(path, "rb") as f:
                out[path] = (f.read(), os.stat(path).st_mtime_ns)
    return out


def _errors(**kwargs):
    return check_strategy(SID, **kwargs)["errors"]


def _assert_error(errors, *parts):
    assert any(all(p in e for p in parts) for e in errors), errors


class TestFindCycle:
    def test_none_on_a_dag(self):
        assert find_cycle({"a", "b", "c"}, {"a": [], "b": ["a"], "c": ["a", "b"]}) is None

    def test_returns_the_cycle(self):
        cycle = find_cycle({"a", "b", "c"}, {"a": ["b"], "b": ["c"], "c": ["a"]})
        assert cycle[0] == cycle[-1] and set(cycle) == {"a", "b", "c"}

    def test_edges_outside_nodes_ignored(self):
        assert find_cycle({"a"}, {"a": ["x"], "x": ["a"]}) is None


class TestCleanDecomposition:
    def test_quiet_on_a_correct_decomposition(self, tmp_dir):
        # Covers every check at once: an onboarding chain with the Rule 6 edge, a
        # Rule 19 pair of Investigations gating the main Implementation, a
        # well-formed branch, and an Investigation-only use of an excluded component.
        _strategy(SAFETY_STRATEGY + SME_STRATEGY.split("# Strategy", 1)[1])
        _epic("E001", component="Feature Store", implementation_type="repo-onboarding")
        _epic("E002", component="Feature Store", implementation_type="konflux-onboarding",
              deps=["E001"])
        _epic("E003", type="Investigation", component="KServe")
        _epic("E004", type="Investigation", component="Platform Operator")
        _epic("E005", component="Feature Store", deps=["E001", "E003", "E004"],
              gated_by=f"{SID}-E003")
        _epic("E006", component="Platform Operator", deps=["E005"])
        _epic("BRANCH-A-E007", component="Dashboard", deps=["E003"], branch="A",
              gated_by=f"{SID}-E003")
        result = check_strategy(SID)
        assert result["errors"] == []
        assert result["warnings"] == []
        assert (result["main_plan"], result["branch"]) == (6, 1)

    def test_single_epic(self, tmp_dir):
        _epic("E001")
        assert _errors() == []


class TestLoading:
    def test_no_epic_files(self, tmp_dir):
        _assert_error(_errors(), "no main-plan epic files")

    def test_only_branch_files(self, tmp_dir):
        _epic("BRANCH-A-E001", branch="A", gated_by=f"{SID}-E009")
        _assert_error(_errors(), "no main-plan epic files")

    def test_schema_invalid_epic(self, tmp_dir):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w") as f:
            f.write(f"---\nepic_id: {SID}-E002\ntype: Feature\n---\n")
        errors = _errors()
        _assert_error(errors, f"{SID}-E002.md", "Missing required field: title")
        _assert_error(errors, "type: 'Feature' not in")

    def test_malformed_yaml(self, tmp_dir):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w") as f:
            f.write("---\nepic_id: [unclosed\n---\n")
        _assert_error(_errors(), f"{SID}-E002.md", "unreadable frontmatter")

    @pytest.mark.parametrize("content", [
        "# E002, no frontmatter fence\n",
        "",
        "\ufeff---\nepic_id: x\n---\n# E002\n",  # a BOM before the opening ---
        "---\n- a list\n- not a mapping\n---\n",
    ], ids=["no-fence", "empty", "bom", "list"])
    def test_no_frontmatter_gets_its_own_hint(self, tmp_dir, content):
        # Setting one field at a time cannot fix such a file: every other required field fails.
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w", encoding="utf-8") as f:
            f.write(content)
        [problem] = _errors()
        assert problem.startswith(f"No frontmatter found in {DIR}/{SID}-E002.md")
        assert "Rewrite the file head" in problem and "Fix each field" not in problem
        assert (f"set {DIR}/{SID}-E002.md epic_id=<value> title=<value> parent_strat=<value> "
                "component=<value> team=<value> type=<value> priority=<value>") in problem

    def test_schema_invalid_epic_keeps_the_per_field_hint(self, tmp_dir):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w") as f:
            f.write(f"---\nepic_id: {SID}-E002\n---\n")
        [problem] = _errors()
        assert "Fix each field with" in problem and "Rewrite the file head" not in problem

    def test_dependency_on_a_schema_invalid_epic_is_not_also_reported_dangling(self, tmp_dir):
        # The structural checks stop at schema problems: E002 has no usable frontmatter, so a
        # "dangling dependency" line for E001 -> E002 would point at the wrong fix.
        _epic("E001", deps=["E002"])
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w") as f:
            f.write(f"---\nepic_id: {SID}-E002\ntype: Feature\n---\n")
        [problem] = _errors()
        assert f"{SID}-E002.md" in problem and "dangling" not in problem

    def test_companion_summary_and_other_strategy_files_ignored(self, tmp_dir):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E001-ai-signals.md"), "w") as f:
            f.write("# signals\n")
        with open(os.path.join(DIR, f"{SID}-decomposition.md"), "w") as f:
            f.write("---\nparent_strat: x\n---\n")
        _epic("E001", sid=SID + "1", deps=["E009"])
        result = check_strategy(SID)
        assert result["errors"] == [] and result["main_plan"] == 1


class TestIdentity:
    # submit.py keys Jira issues and Blocks links by the frontmatter epic_id.
    def test_epic_id_must_equal_the_file_name(self, tmp_dir):
        _epic("E001")
        write_frontmatter(os.path.join(DIR, f"{SID}-E002.md"),
                          {"epic_id": f"{SID}-E001", "title": "copy", "parent_strat": SID,
                           "component": "Dashboard", "team": "T", "type": "Implementation",
                           "priority": "P0"}, "epic-task")
        _assert_error(_errors(), f"{SID}-E002.md has epic_id='{SID}-E001'")

    def test_parent_strat_must_be_the_strategy(self, tmp_dir):
        _epic("E001", parent_strat="RHAISTRAT-1")
        _assert_error(_errors(), f"{SID}-E001 has parent_strat='RHAISTRAT-1'")

    def test_summary_of_another_strategy_blocks_set_complete(self, tmp_dir):
        _epic("E001")
        path = _summary(parent_strat="RHAISTRAT-1")
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert read_frontmatter(path)[0].get("decompose_complete") is False


class TestDag:
    def test_cycle(self, tmp_dir):
        _epic("E001", deps=["E002"])
        _epic("E002", deps=["E001"])
        _assert_error(_errors(), "dependency cycle:", f"{SID}-E001", f"{SID}-E002")

    def test_cycle_confined_to_a_branch(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("E002", deps=["E001"], gated_by=f"{SID}-E001")
        for short, other in (("BRANCH-A-E003", "BRANCH-A-E004"), ("BRANCH-A-E004", "BRANCH-A-E003")):
            _epic(short, deps=["E001", other], branch="A", gated_by=f"{SID}-E001")
        _assert_error(_errors(), "dependency cycle:", "BRANCH-A-E003")

    def test_dangling_dependency(self, tmp_dir):
        _epic("E001", deps=["E009"])
        _assert_error(_errors(), f"{SID}-E001 depends on '{SID}-E009'", "dangling")

    def test_dangling_dependency_of_a_branch_epic(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("E002", deps=["E001"], gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E003", deps=["E001", "E009"], branch="A", gated_by=f"{SID}-E001")
        _assert_error(_errors(), f"{SID}-BRANCH-A-E003 depends on '{SID}-E009'", "dangling")

    def test_main_plan_dependency_on_a_branch_epic(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("BRANCH-A-E002", deps=["E001"], branch="A", gated_by=f"{SID}-E001")
        _epic("E003", deps=["BRANCH-A-E002"])
        _assert_error(_errors(), f"main-plan epic {SID}-E003 depends on branch epic {SID}-BRANCH-A-E002")

    def test_branch_epic_may_depend_on_its_sibling(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("E002", deps=["E001"], gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E003", deps=["E001"], branch="A", gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E004", deps=["E001", "BRANCH-A-E003"], branch="A", gated_by=f"{SID}-E001")
        assert _errors() == []


class TestDependencyEntries:
    # submit.py uses the entries verbatim: a number breaks its plan display, a padded id its links.
    @pytest.mark.parametrize("entry", [5, "", f" {SID}-E001", None])
    def test_entry_submission_cannot_use_is_reported_and_nothing_written(self, tmp_dir, entry):
        _epic("E001")
        write_frontmatter(os.path.join(DIR, f"{SID}-E002.md"),
                          {"epic_id": f"{SID}-E002", "title": "t", "parent_strat": SID,
                           "component": "Dashboard", "team": "T", "type": "Implementation",
                           "priority": "P0", "dependencies": [entry]}, "epic-task")
        _summary()
        _assert_error(_errors(), f"{SID}-E002 has dependencies entry {entry!r}")
        before = _snapshot()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert _snapshot() == before

    # `frontmatter.py set <epic> dependencies=null` stores None, which the schema accepts for the
    # optional field; submit.py then iterates it when it creates the Blocks links, after the Jira
    # issues already exist.
    @staticmethod
    def _set(path, *fields):
        """Run `frontmatter.py set <path> <field>=<value> ...`, as the agent does."""
        frontmatter.cmd_set(argparse.Namespace(file=path, fields=list(fields), schema_type=None))

    def test_null_dependencies_is_reported_in_both_modes(self, tmp_dir):
        path = _epic("E001")
        self._set(path, "dependencies=null")
        assert read_frontmatter(path)[0]["dependencies"] is None
        _summary()
        for set_complete in (False, True):
            errors = _errors(set_complete=set_complete)
            assert len(errors) == 1, errors
            _assert_error(errors, f"{SID}-E001 has dependencies=None", "must be a list",
                          "dependencies=[]")

    def test_null_dependencies_blocks_set_complete_and_writes_nothing(self, tmp_dir, capsys):
        path = _epic("E001")
        self._set(path, "dependencies=null")
        summary = _summary()
        before = _snapshot()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert _snapshot() == before
        assert read_frontmatter(summary)[0].get("decompose_complete") is False
        out = capsys.readouterr().out
        assert "dependencies=[]" in out and "decompose_complete NOT set" in out

    def test_null_dependencies_on_a_branch_epic_is_reported(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("E002", deps=["E001"], gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E003", branch="A", gated_by=f"{SID}-E001", dependencies=None)
        _assert_error(_errors(), f"{SID}-BRANCH-A-E003 has dependencies=None", "dependencies=[]")

    def test_the_suggested_fix_passes(self, tmp_dir):
        path = _epic("E001", dependencies=None)
        summary = _summary()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        self._set(path, "dependencies=[]")
        assert check_decomposition.main([SID, "--set-complete"]) == 0
        assert read_frontmatter(summary)[0]["decompose_complete"] is True

    def test_the_suggested_command_is_quoted_for_the_shell(self, tmp_dir):
        # Unquoted, zsh reads dependencies=[] as a glob and aborts with "no matches found"
        # before frontmatter.py runs. Quoted, every shell passes the word through as is.
        path = _epic("E001", dependencies=None)
        [problem] = _errors()
        command = re.search(r"Fix with: (python3 scripts/frontmatter\.py set <epic file> '[^']*')",
                            problem).group(1)
        argv = shlex.split(command.replace("<epic file>", shlex.quote(path)))
        assert argv[4:] == ["dependencies=[]"]
        self._set(path, *argv[4:])
        assert read_frontmatter(path)[0]["dependencies"] == []
        assert _errors() == []

    def test_an_absent_key_or_an_empty_list_is_fine(self):
        assert dependency_entry_problems("E", {}) == []
        assert dependency_entry_problems("E", {"dependencies": []}) == []
        [problem] = dependency_entry_problems("E", {"dependencies": None})
        assert problem.startswith("E has dependencies=None")


class TestBranchFrontmatter:
    @pytest.fixture
    def plan(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("E002", deps=["E001"], gated_by=f"{SID}-E001")

    def test_missing_branch(self, plan):
        _epic("BRANCH-A-E003", deps=["E001"], gated_by=f"{SID}-E001")
        _assert_error(_errors(), f"branch epic {SID}-BRANCH-A-E003 is missing 'branch'")

    def test_missing_gated_by(self, plan):
        _epic("BRANCH-A-E003", deps=["E001"], branch="A")
        _assert_error(_errors(), f"branch epic {SID}-BRANCH-A-E003 is missing 'gated_by'")

    def test_gated_by_nonexistent_epic(self, plan):
        _epic("BRANCH-A-E003", deps=["E001"], branch="A", gated_by=f"{SID}-E009")
        _assert_error(_errors(), "gates on nonexistent epic", f"{SID}-E009")

    def test_gated_by_not_in_dependencies(self, plan):
        _epic("BRANCH-A-E003", branch="A", gated_by=f"{SID}-E001")
        _assert_error(_errors(), f"gated_by={SID}-E001 but it is not in its dependencies")

    def test_well_formed_branch_is_quiet(self, plan):
        _epic("BRANCH-A-E003", deps=["E001"], branch="A", gated_by=f"{SID}-E001")
        assert _errors() == []

    def test_branch_letter_must_match_the_file_name(self, plan):
        _epic("BRANCH-A-E003", deps=["E001"], branch="B", gated_by=f"{SID}-E001")
        _assert_error(_errors(), f"branch epic {SID}-BRANCH-A-E003 has branch='B'")

    @pytest.mark.parametrize("letter", ["a", " A", "A "])
    def test_letter_must_match_exactly(self, plan, letter):
        # submit.py groups branch plans by the raw `branch` value and names the attachment
        # after branch.lower(): 'A' and 'a' would be two plans with one file name.
        _epic("BRANCH-A-E003", deps=["E001"], branch=letter, gated_by=f"{SID}-E001")
        [problem] = _errors()
        assert problem.startswith(f"branch epic {SID}-BRANCH-A-E003 has branch={letter!r}")
        assert "set branch=A exactly" in problem

    def test_gate_on_a_main_plan_implementation(self, plan):
        _epic("BRANCH-A-E003", deps=["E002"], branch="A", gated_by=f"{SID}-E002")
        _assert_error(_errors(), f"gated_by={SID}-E002, which is not a main-plan Investigation")

    @pytest.mark.parametrize("gate_type", ["Investigation", "Implementation"])
    def test_gate_on_a_branch_epic(self, plan, gate_type):
        # As an Investigation, the gating epic's being a branch epic is the only reason to
        # refuse it: submit.py would drop the plan, since a branch epic has no Jira issue.
        _epic("BRANCH-A-E003", type=gate_type, deps=["E001"], branch="A", gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E004", deps=["BRANCH-A-E003"], branch="A", gated_by=f"{SID}-BRANCH-A-E003")
        [problem] = _errors()
        assert f"gated_by={SID}-BRANCH-A-E003, which is not a main-plan Investigation" in problem


class TestRule19:
    def test_keyword_detection(self):
        assert is_safety_critical("Add RBAC isolation to the serving endpoints.")
        assert is_safety_critical("enforce Authorization on shared endpoints")
        assert is_safety_critical("run untrusted code in a sandbox")
        assert not is_safety_critical("Update the dashboard captions and screenshots.")
        assert not is_safety_critical("")

    def test_status_separate_investigations_both_blocking(self):
        ok, _ = rule19_status({
            "I1": {"type": "Investigation"},
            "I2": {"type": "Investigation"},
            "M": {"type": "Implementation", "dependencies": ["I1", "I2"]},
        })
        assert ok

    def test_status_merged_into_one_investigation(self):
        ok, detail = rule19_status({
            "I1": {"type": "Investigation"},
            "M": {"type": "Implementation", "dependencies": ["I1"]},
        })
        assert not ok and "I1" in detail

    def test_status_no_implementation_blocked_by_both(self):
        ok, _ = rule19_status({
            "I1": {"type": "Investigation"},
            "I2": {"type": "Investigation"},
            "M": {"type": "Implementation", "dependencies": ["I1"]},
            "N": {"type": "Implementation", "dependencies": ["I2"]},
        })
        assert not ok

    def test_status_one_investigation_listed_twice_does_not_count_as_two(self):
        ok, _ = rule19_status({
            "I1": {"type": "Investigation"},
            "I2": {"type": "Investigation"},
            "M": {"type": "Implementation", "dependencies": ["I1", "I1"]},
        })
        assert not ok

    def test_fires_on_a_safety_critical_strategy_without_investigations(self, tmp_dir):
        _strategy(SAFETY_STRATEGY)
        _epic("E001")
        _epic("E002", deps=["E001"])
        _assert_error(_errors(), "Rule 19", "--rule19-confirmed")

    def test_fires_when_one_investigation_only_gates_the_implementation(self, tmp_dir):
        _strategy(SAFETY_STRATEGY)
        _epic("E001", type="Investigation")
        _epic("E002", type="Investigation")
        _epic("E003", deps=["E001"], gated_by=f"{SID}-E001")
        _epic("E004", deps=["E002"], gated_by=f"{SID}-E002")
        # The ids are listed in a stable (sorted) order, whatever PYTHONHASHSEED is.
        _assert_error(_errors(), "Rule 19", f"Investigation epics found: ['{SID}-E001', '{SID}-E002']")

    def test_branch_investigations_do_not_count(self, tmp_dir):
        # BRANCH-A-E003 depends on two distinct Investigations, but one is a branch epic, so
        # the main plan has a single Investigation. Counted over every epic, Rule 19 would pass.
        _strategy(SAFETY_STRATEGY)
        _epic("E001", type="Investigation")
        _epic("BRANCH-A-E002", type="Investigation", deps=["E001"], branch="A",
              gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E003", deps=["E001", "BRANCH-A-E002"], branch="A", gated_by=f"{SID}-E001")
        _epic("E004", deps=["E001"], gated_by=f"{SID}-E001")
        [problem] = _errors()
        assert "Rule 19" in problem
        assert (f"Investigation epics found: ['{SID}-E001']; "
                "Implementations gated by >=2 Investigations: none") in problem

    def test_quiet_when_wired(self, tmp_dir):
        _strategy(SAFETY_STRATEGY)
        _epic("E001", type="Investigation")
        _epic("E002", type="Investigation")
        _epic("E003", deps=["E001", "E002"], gated_by=f"{SID}-E001")
        assert _errors() == []

    def test_quiet_on_a_strategy_that_is_not_safety_critical(self, tmp_dir):
        _epic("E001")
        _epic("E002", deps=["E001"])
        assert _errors() == []

    def test_override(self, tmp_dir):
        _strategy(SAFETY_STRATEGY)
        _epic("E001")
        result = check_strategy(SID, rule19_confirmed=True)
        assert result["errors"] == []
        assert result["skipped"] == ["Rule 19 (--rule19-confirmed)"]

    def test_incidental_keyword_fires(self, tmp_dir):
        # Characterization of the known false positive: any keyword anywhere in the
        # strategy counts, here "isolat" in a sentence about test namespaces.
        _strategy("# Strategy\n\n## Business Need\n\nIntegration tests run in an isolated namespace.\n")
        _epic("E001")
        _assert_error(_errors(), "Rule 19")

    def test_override_does_not_skip_other_checks(self, tmp_dir):
        _strategy(SAFETY_STRATEGY)
        _epic("E001", deps=["E009"])
        errors = _errors(rule19_confirmed=True)
        assert len(errors) == 1
        _assert_error(errors, "dangling")

    @pytest.mark.parametrize("triage", ["below-threshold", "docs-only"])
    def test_skipped_on_a_triaged_plan(self, tmp_dir, triage):
        # Step 0 stops before the generation rules, so a triaged one-epic plan never gets Rule 19.
        _strategy("# Strategy\n\nDocument the RBAC model for model endpoints.\n")
        _epic("E001", implementation_type="docs-authoring")
        _summary(triage=triage, triage_rationale="one epic")
        result = check_strategy(SID)
        assert result["errors"] == []
        assert result["skipped"] == [f"Rule 19 (triage={triage}: Step 0 stops before the generation rules)"]

    def test_untriaged_plan_still_fires(self, tmp_dir):
        _strategy(SAFETY_STRATEGY)
        _epic("E001")
        _summary()
        _assert_error(_errors(), "Rule 19")


class TestRule6:
    def test_missing_edge(self, tmp_dir):
        _epic("E001", component="Feature Store", implementation_type="repo-onboarding")
        _epic("E002", component="Feature Store")
        _assert_error(_errors(), f"{SID}-E002 is the general implementation of component 'Feature Store'",
                      f"add '{SID}-E001' to {SID}-E002's dependencies")

    def test_quiet_with_the_edge(self, tmp_dir):
        _epic("E001", component="Feature Store", implementation_type="repo-onboarding")
        _epic("E002", component="Feature Store", deps=["E001"])
        assert _errors() == []

    def test_other_components_not_blocked(self, tmp_dir):
        _epic("E001", component="Feature Store", implementation_type="repo-onboarding")
        _epic("E002", component="Feature Store", deps=["E001"])
        _epic("E003", component="Dashboard")
        assert _errors() == []

    def test_special_implementation_types_exempt(self, tmp_dir):
        _epic("E001", component="Feature Store", implementation_type="repo-onboarding")
        _epic("E002", component="Feature Store", implementation_type="license-validation")
        _epic("E003", component="Feature Store", implementation_type="konflux-onboarding",
              deps=["E001"])
        _epic("E004", component="Feature Store", type="Investigation")
        assert _errors() == []

    def test_component_match_ignores_case(self):
        epics = {
            "R1": {"type": "Implementation", "implementation_type": "repo-onboarding",
                   "component": "Feature Store"},
            "G1": {"type": "Implementation", "implementation_type": None,
                   "component": "feature store", "dependencies": []},
        }
        [problem] = rule6_violations(epics, set(epics))
        assert "G1" in problem and "R1" in problem

    def test_branch_repo_onboarding_not_considered(self):
        epics = {
            "BR": {"type": "Implementation", "implementation_type": "repo-onboarding",
                   "component": "Feature Store"},
            "G1": {"type": "Implementation", "component": "Feature Store"},
        }
        assert rule6_violations(epics, {"G1"}) == []

    def test_needs_component_epics_are_checked_too(self, tmp_dir):
        # A new component has no canonical name yet, and Rule 20 onboards exactly such components.
        _epic("E001", component="Brand New Runtime", needs_component=True,
              implementation_type="repo-onboarding")
        _epic("E002", component="Brand New Runtime", needs_component=True)
        _assert_error(_errors(), f"{SID}-E002 is the general implementation of component "
                      "'Brand New Runtime'", f"add '{SID}-E001'")


class TestRule20Template:
    """Rule 20's onboarding chain, wired exactly as the decompose policy words it, passes Rule 6."""

    @staticmethod
    def _after(node):
        """The implementation types Rule 20 lists in "<node> (after X and Y; ...)"."""
        with open(DECOMPOSE_POLICY, encoding="utf-8") as f:
            [rule] = [line for line in f if line.startswith("20. ")]
        m = re.search(re.escape(node) + r" \(after ([^;)]*)", rule)
        assert m, rule
        return re.split(r",\s*|\s+and\s+", m.group(1).strip())

    def test_the_chain_as_worded_passes_the_gate(self, tmp_dir):
        konflux_after = self._after("`konflux-onboarding`")
        general_after = self._after("general implementation")
        assert "repo-onboarding" in general_after, general_after  # Rule 6
        ids = {"repo-onboarding": "E001", "license-validation": "E002", "konflux-onboarding": "E003"}
        _epic("E001", component="Feature Store", implementation_type="repo-onboarding")
        _epic("E002", component="Feature Store", implementation_type="license-validation")
        _epic("E003", component="Feature Store", implementation_type="konflux-onboarding",
              deps=[ids[t] for t in konflux_after])
        _epic("E004", component="Feature Store", deps=[ids[t] for t in general_after])
        assert _errors() == []


class TestStaffInputExclusions:
    def test_section_ends_at_the_next_heading_of_the_same_level(self):
        section = extract_sme_section(SME_STRATEGY)
        assert "ruled out" in section and "Patch KServe" not in section

    def test_subheadings_stay_in_the_section(self):
        text = "## Staff Engineer Input\n\nIntro.\n\n### Detail\n\nNo changes to KServe.\n\n## Next\n"
        assert "No changes to KServe" in extract_sme_section(text)

    def test_exclusion_detected(self):
        assert sme_excluded_components(SME_STRATEGY, COMPONENTS) == {"KServe"}

    def test_component_before_the_phrase(self):
        text = "## Staff Engineer Input\n\nKServe changes are ruled out for this release."
        assert sme_excluded_components(text, COMPONENTS) == {"KServe"}

    def test_negation_is_not_an_exclusion(self):
        text = "## Staff Engineer Input\n\nWe do not rule out changing KServe; patches remain an option."
        assert sme_excluded_components(text, COMPONENTS) == set()

    @pytest.mark.parametrize("sentence", [
        "This doesn't rule out changing KServe.",      # do(?:es)?n'?t rul\w* out
        "We don't rule out patching KServe.",
        "KServe is not excluded from the scope.",       # not exclude
        "Changes to KServe are not out of scope.",      # not out of scope
    ])
    def test_each_negation_pattern(self, sentence):
        # Each sentence also contains an exclusion phrase, so only its negation keeps KServe in.
        assert sme_excluded_components(f"## Staff Engineer Input\n\n{sentence}", COMPONENTS) == set()

    @pytest.mark.parametrize("separator", [". ", "; "])
    def test_negation_covers_only_its_own_sentence_or_clause(self, separator):
        text = (f"## Staff Engineer Input\n\nWe do not rule out changing KServe{separator}"
                "no changes to Dashboard.")
        assert sme_excluded_components(text, COMPONENTS) == {"Dashboard"}

    def test_a_phrase_does_not_reach_into_the_next_sentence(self):
        # Pins the sentence split: the window alone would reach Dashboard (13 characters on).
        text = "## Staff Engineer Input\n\nWe rule out approach A. Dashboard owns the UI."
        assert sme_excluded_components(text, COMPONENTS) == set()

    # The reviewer's cases. The second is the sentence shape Step 1.5's worked example uses:
    # the component after the `;` is the one the Implementation moves to.
    @pytest.mark.parametrize("sentence,excluded", [
        ("We rule out changing Notebooks; changes go to vLLM.", {"Notebooks"}),
        ("Changing vLLM is ruled out; use AI Core Platform for the hook.", {"vLLM"}),
    ])
    def test_the_after_window_stops_at_a_semicolon(self, sentence, excluded):
        text = f"## Staff Engineer Input\n\n{sentence}\n"
        assert sme_excluded_components(text, REAL_COMPONENTS) == excluded

    @pytest.mark.parametrize("sentence", [
        "Dashboard owns the UI; KServe changes are ruled out.",
        "Changes to KServe are ruled out, but Dashboard gets a new page.",
        "We rule out changing KServe and instead extend Dashboard.",
        "KServe changes are out of scope, whereas Dashboard adds a panel.",
    ])
    def test_windows_stop_at_clause_boundaries(self, sentence):
        text = f"## Staff Engineer Input\n\n{sentence}"
        assert sme_excluded_components(text, COMPONENTS) == {"KServe"}

    @pytest.mark.parametrize("sentence", [
        "No changes to KServe, Dashboard or Feature Store.",  # a list: commas do not end a clause
        "Out of scope: changes to KServe, Dashboard and Feature Store.",
    ])
    def test_a_listed_exclusion_covers_every_listed_component(self, sentence):
        text = f"## Staff Engineer Input\n\n{sentence}"
        assert sme_excluded_components(text, COMPONENTS) == {"KServe", "Dashboard", "Feature Store"}

    def test_a_nested_name_is_not_a_mention_of_its_own(self):
        assert canonical_mentions("no changes to vllm runtime", ["vLLM", "vLLM Runtime"]) == [
            (14, 26, "vLLM Runtime")]
        assert canonical_mentions("vllm and vllm runtime", ["vLLM", "vLLM Runtime"]) == [
            (0, 4, "vLLM"), (9, 21, "vLLM Runtime")]

    def test_the_production_list_has_nested_names(self):
        # Guards the parametrized test below against an empty list.
        assert ("vLLM", "vLLM Runtime") in NESTED_REAL_COMPONENTS
        assert len(NESTED_REAL_COMPONENTS) >= 9

    @pytest.mark.parametrize("short,long", NESTED_REAL_COMPONENTS,
                             ids=[f"{s}|{l}" for s, l in NESTED_REAL_COMPONENTS])
    def test_excluding_a_longer_name_spares_the_nested_one(self, short, long):
        text = (f"## Staff Engineer Input\n\nNo changes to {long} are in scope; "
                "the work lives in the Inference Gateway.\n")
        assert sme_excluded_components(text, REAL_COMPONENTS) == {long}
        assert sme_excluded_components(text.replace(long, short), REAL_COMPONENTS) == {short}

    @pytest.mark.parametrize("name", ["AutoRAG", "RAG_Agentic"])
    def test_names_joined_without_a_word_boundary_are_distinct(self, name):
        text = f"## Staff Engineer Input\n\nNo changes to {name}.\n"
        assert sme_excluded_components(text, REAL_COMPONENTS) == {name}

    def test_gate_on_a_nested_name_with_the_production_list(self, tmp_dir):
        with open(".context/rhai-components.txt", "w") as f:
            f.write("\n".join(REAL_COMPONENTS) + "\n")
        _strategy("# Strategy\n\n## Staff Engineer Input\n\nNo changes to vLLM Runtime are in "
                  "scope; the work lives in the Inference Gateway.\n")
        _epic("E001", component="vLLM")
        _epic("E002", component="Inference Gateway")
        assert _errors() == []
        _epic("E003", component="vLLM Runtime")
        [problem] = _errors()
        assert f"rules out changing component 'vLLM Runtime', but {SID}-E003" in problem

    def test_gate_on_the_step_1_5_shape(self, tmp_dir):
        # The decomposition Step 1.5 asks for: the Implementation moves to the named mechanism,
        # and the excluded component keeps only an Investigation.
        with open(".context/rhai-components.txt", "w") as f:
            f.write("\n".join(REAL_COMPONENTS) + "\n")
        _strategy("# Strategy\n\n## Staff Engineer Input\n\n"
                  "Changing vLLM is ruled out; use AI Core Platform for the hook.\n")
        _epic("E001", type="Investigation", component="vLLM")
        _epic("E002", component="AI Core Platform", deps=["E001"], gated_by=f"{SID}-E001")
        assert _errors() == []

    def test_component_comparison_ignores_case(self, tmp_dir):
        # As in Rule 6; the revise agent's flag-less run does not check names at all.
        _strategy(SME_STRATEGY)
        _epic("E001", component="kserve")
        _assert_error(_errors(), "rules out changing component 'kserve'", f"{SID}-E001")

    def test_a_fenced_comment_does_not_end_the_section(self):
        text = ("## Staff Engineer Input\n\n```yaml\n# a comment, not a heading\nreplicas: 0\n```\n\n"
                "No changes to KServe.\n\n## Next\n\nNo changes to Dashboard.\n")
        assert "No changes to KServe." in extract_sme_section(text)
        assert sme_excluded_components(text, COMPONENTS) == {"KServe"}

    def test_a_fenced_heading_does_not_start_the_section(self):
        text = ("# Strategy\n\n```\n# Staff Engineer Input: see below\n```\n\n## Out of Scope\n\n"
                "No changes to Dashboard.\n\n## Staff Engineer Input\n\nNo changes to KServe.\n")
        assert extract_sme_section(text).strip() == "No changes to KServe."
        assert sme_excluded_components(text, COMPONENTS) == {"KServe"}

    def test_strip_fences(self):
        assert strip_fences("a\n~~~\n# x\n~~~\nb\n") == "a\n\n\n\nb\n"
        assert strip_fences("a\n````\n```\n# x\n````\nb") == "a\n\n\n\n\nb"  # a shorter fence is content
        assert strip_fences("a\n```\n# x\n") == "a\n\n\n"  # an unclosed fence runs to the end

    def test_no_section(self):
        assert sme_excluded_components("# Strategy\n\nNo changes to KServe.", COMPONENTS) == set()

    def test_phrase_without_a_canonical_component(self):
        text = "## Staff Engineer Input\n\nRules out changing the upstream KEDA CRDs."
        assert sme_excluded_components(text, COMPONENTS) == set()

    def test_component_far_from_the_phrase(self):
        text = ("## Staff Engineer Input\n\nWe rule out the in-cluster scheduler approach entirely; "
                "instead the Platform Operator team will implement the reconciliation in their controller.")
        assert sme_excluded_components(text, COMPONENTS) == set()

    @staticmethod
    def _gap(n):
        """n characters of filler between a phrase and a component name."""
        return " " + "a" * (n - 2) + " "

    @pytest.mark.parametrize("gap,excluded", [(check_decomposition.SME_WINDOW_AFTER, {"KServe"}),
                                              (check_decomposition.SME_WINDOW_AFTER + 1, set())])
    def test_window_after_the_phrase(self, gap, excluded):
        text = f"## Staff Engineer Input\n\nNo changes to{self._gap(gap)}KServe."
        assert sme_excluded_components(text, COMPONENTS) == excluded

    @pytest.mark.parametrize("gap,excluded", [(check_decomposition.SME_WINDOW_BEFORE, {"KServe"}),
                                              (check_decomposition.SME_WINDOW_BEFORE + 1, set())])
    def test_window_before_the_phrase(self, gap, excluded):
        text = f"## Staff Engineer Input\n\nKServe{self._gap(gap)}ruled out."
        assert sme_excluded_components(text, COMPONENTS) == excluded

    @pytest.mark.parametrize("heading", [
        "## Staff Engineer Input",
        "## Staff Engineer / SME Input",  # strat-creator's heading, used by the real-tier strategies
        "### staff engineer / sme input",
        "## Staff Engineer (SME) Input: signed off",
    ])
    def test_heading_variants_are_recognised(self, heading):
        text = (f"# Strategy\n\n{heading}\n\nNo changes to KServe.\n\n"
                "## Technical Approach\n\nNo changes to Dashboard.\n")
        assert extract_sme_section(text).strip() == "No changes to KServe."
        assert sme_excluded_components(text, COMPONENTS) == {"KServe"}

    def test_slash_heading_section_ends_at_the_next_heading_of_the_same_level(self):
        text = ("## Staff Engineer / SME Input\n\nIntro.\n\n### Detail\n\nNo changes to KServe.\n\n"
                "## Technical Approach\n\nNo changes to Dashboard.\n")
        section = extract_sme_section(text)
        assert "No changes to KServe" in section and "Dashboard" not in section
        assert sme_excluded_components(text, COMPONENTS) == {"KServe"}

    @pytest.mark.parametrize("strategy", [SME_STRATEGY, SME_SLASH_STRATEGY], ids=["plain", "slash"])
    def test_implementation_on_the_excluded_component_fires(self, tmp_dir, strategy):
        _strategy(strategy)
        _epic("E001", component="KServe")
        _assert_error(_errors(), "rules out changing component 'KServe'", f"{SID}-E001",
                      "--sme-scope-confirmed")

    def test_implementation_on_the_excluded_component_blocks_set_complete_under_the_slash_heading(
            self, tmp_dir):
        _strategy(SME_SLASH_STRATEGY)
        _epic("E001", component="KServe")
        _summary()
        before = _snapshot()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert _snapshot() == before
        assert check_decomposition.main([SID, "--sme-scope-confirmed", "--set-complete"]) == 0

    @pytest.mark.parametrize("strategy", [SME_STRATEGY, SME_SLASH_STRATEGY], ids=["plain", "slash"])
    def test_investigation_on_the_excluded_component_is_quiet(self, tmp_dir, strategy):
        _strategy(strategy)
        _epic("E001", type="Investigation", component="KServe")
        _epic("E002", component="Platform Operator", deps=["E001"], gated_by=f"{SID}-E001")
        assert _errors() == []

    def test_branch_implementation_not_checked(self, tmp_dir):
        _strategy(SME_STRATEGY)
        _epic("E001", type="Investigation", component="KServe")
        _epic("E002", component="Platform Operator", deps=["E001"], gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E003", component="KServe", deps=["E001"], branch="A", gated_by=f"{SID}-E001")
        assert _errors() == []

    def test_override(self, tmp_dir):
        _strategy(SME_STRATEGY)
        _epic("E001", component="KServe")
        result = check_strategy(SID, sme_scope_confirmed=True)
        assert result["errors"] == []
        assert result["skipped"] == ["Staff Engineer Input exclusions (--sme-scope-confirmed)"]

    def test_skipped_without_a_component_list(self, tmp_dir):
        _strategy(SME_STRATEGY)
        _epic("E001", component="KServe")
        os.remove(".context/rhai-components.txt")
        result = check_strategy(SID)
        assert result["errors"] == []
        assert "not found" in result["skipped"][0]

    def test_an_empty_component_list_is_not_reported_missing(self, tmp_dir):
        # The file exists, so the component gate runs on it (every epic INVALID); the SME
        # check must not say the same file was "not found".
        open(".context/rhai-components.txt", "w").close()
        _strategy(SME_STRATEGY)
        _epic("E001", component="KServe")
        _summary()
        result = check_strategy(SID, set_complete=True)
        assert result["skipped"] == []
        _assert_error(result["errors"], "INVALID", f"{SID}-E001")


class TestWarnings:
    def test_investigation_nothing_depends_on(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("E002")
        result = check_strategy(SID)
        assert result["errors"] == []
        assert result["warnings"] == [
            f"Investigation {SID}-E001 has no dependent epics (nothing is gated on its outcome)"]

    def test_missing_strategy_file(self, tmp_dir):
        os.remove(f"artifacts/strat-tasks/{SID}.md")
        _epic("E001")
        result = check_strategy(SID)
        assert result["errors"] == [] and "not found" in result["warnings"][0]


class TestCli:
    def test_exit_zero_and_ok_line(self, tmp_dir, capsys):
        _epic("E001")
        assert check_decomposition.main([SID]) == 0
        assert "OK: no structural problems found (main-plan epics: 1, branch epics: 0)" in capsys.readouterr().out

    def test_exit_one_lists_every_problem(self, tmp_dir, capsys):
        _epic("E001", deps=["E008"])
        _epic("E002", deps=["E009"])
        assert check_decomposition.main([SID]) == 1
        out = capsys.readouterr().out
        assert "FAIL: 2 structural problem(s) found" in out
        assert f"'{SID}-E008'" in out and f"'{SID}-E009'" in out

    def test_rule19_confirmed_flag(self, tmp_dir, capsys):
        _strategy(SAFETY_STRATEGY)
        _epic("E001")
        assert check_decomposition.main([SID]) == 1
        assert check_decomposition.main([SID, "--rule19-confirmed"]) == 0
        assert "SKIPPED: Rule 19 (--rule19-confirmed)" in capsys.readouterr().out

    def test_sme_scope_confirmed_flag(self, tmp_dir):
        _strategy(SME_STRATEGY)
        _epic("E001", component="KServe")
        assert check_decomposition.main([SID]) == 1
        assert check_decomposition.main([SID, "--sme-scope-confirmed"]) == 0

    def test_writes_nothing(self, tmp_dir):
        # Without --set-complete the checker never writes, pass or fail.
        _strategy(SAFETY_STRATEGY)
        _epic("E001")
        _summary()
        before = _snapshot()
        assert check_decomposition.main([SID]) == 1
        assert check_decomposition.main([SID, "--rule19-confirmed"]) == 0
        assert _snapshot() == before

    def test_multi_line_problems_are_indented(self, tmp_dir, capsys):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w") as f:
            f.write(f"---\nepic_id: {SID}-E002\n---\n")
        assert check_decomposition.main([SID]) == 1
        out = capsys.readouterr().out
        assert "FAIL: 1 structural problem(s) found" in out
        assert "\n      - Missing required field: title" in out

    def test_usage(self):
        with pytest.raises(SystemExit) as exc:
            check_decomposition.main([])
        assert exc.value.code == 2

    def test_set_complete_help_names_the_blocking_statuses(self, capsys):
        # FLAGGED needs_component epics pass, so "every component is canonical" would be wrong.
        with pytest.raises(SystemExit):
            check_decomposition.main(["--help"])
        option_help = " ".join(capsys.readouterr().out.split()).split("--set-complete")[-1]
        labels = [s.replace("_", " ").upper() for s in check_decomposition.COMPONENT_BLOCKING]
        assert f"reports no {', '.join(labels[:-1])} or {labels[-1]} epic" in option_help
        assert "FLAGGED needs_component epics pass" in option_help


class TestSetComplete:
    def _complete(self, path):
        return read_frontmatter(path)[0].get("decompose_complete")

    def test_sets_decompose_complete_on_a_passing_run(self, tmp_dir, capsys):
        _epic("E001")
        path = _summary(epic_count=7)
        assert check_decomposition.main([SID, "--set-complete"]) == 0
        data, body = read_frontmatter(path)
        assert data["decompose_complete"] is True
        assert data["epic_count"] == 7 and data["parent_strat"] == SID  # counts are #68's, untouched
        assert "## Epic List" in body
        assert "OK: decompose_complete=true set" in capsys.readouterr().out

    def test_writes_nothing_on_a_failing_run(self, tmp_dir, capsys):
        _epic("E001", deps=["E009"])
        _summary()
        before = _snapshot()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert _snapshot() == before
        assert "decompose_complete NOT set" in capsys.readouterr().out

    def test_refuses_without_a_summary(self, tmp_dir):
        _epic("E001")
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert not os.path.exists(os.path.join(DIR, f"{SID}-decomposition.md"))
        _assert_error(_errors(set_complete=True), "decomposition summary", "does not exist")

    def test_missing_summary_is_not_an_error_without_the_flag(self, tmp_dir):
        _epic("E001")
        assert _errors() == []

    def test_summary_that_fails_its_schema_is_reported(self, tmp_dir, capsys):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-decomposition.md"), "w") as f:
            f.write("## Epic List\n\nno frontmatter: Step 8a was skipped\n")
        before = _snapshot()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert _snapshot() == before
        assert "summary frontmatter invalid, decompose_complete not set" in capsys.readouterr().out

    def test_summary_with_malformed_yaml_is_reported_without_a_traceback(self, tmp_dir, capsys):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-decomposition.md"), "w") as f:
            f.write(f"---\nparent_strat: [{SID}\n---\n## Epic List\n")
        before = _snapshot()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert _snapshot() == before
        assert "FAIL: summary could not be written (" in capsys.readouterr().out

    def test_overrides_combine_with_set_complete(self, tmp_dir):
        _strategy(SAFETY_STRATEGY)
        _epic("E001")
        path = _summary()
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert self._complete(path) is False
        assert check_decomposition.main([SID, "--rule19-confirmed", "--set-complete"]) == 0
        assert self._complete(path) is True

    def test_refuses_on_a_non_canonical_component(self, tmp_dir):
        _epic("E001", component="Dashbord")
        path = _summary()
        _assert_error(_errors(set_complete=True), "INVALID", f"{SID}-E001", "'Dashbord'")
        assert check_decomposition.main([SID, "--set-complete"]) == 1
        assert self._complete(path) is False

    def test_refuses_on_a_non_canonical_branch_component(self, tmp_dir):
        _epic("E001", type="Investigation")
        _epic("E002", deps=["E001"], gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E003", deps=["E001"], branch="A", gated_by=f"{SID}-E001", component="Bogus")
        _summary()
        _assert_error(_errors(set_complete=True), "INVALID", f"{SID}-BRANCH-A-E003")

    def test_refuses_on_a_conflicting_needs_component_flag(self, tmp_dir):
        _epic("E001", needs_component=True)  # component "Dashboard" is canonical
        _summary()
        _assert_error(_errors(set_complete=True), "CONFLICT", f"{SID}-E001")

    def test_flagged_needs_component_epic_does_not_block(self, tmp_dir):
        _epic("E001", component="Brand New Runtime", needs_component=True)
        path = _summary()
        assert check_decomposition.main([SID, "--set-complete"]) == 0
        assert self._complete(path) is True

    def test_component_names_not_checked_without_the_flag(self, tmp_dir):
        # Revise runs check_components.py itself (its Step 4); the checker leaves names alone.
        _epic("E001", component="Dashbord")
        assert _errors() == []

    def test_component_gate_skipped_without_a_component_list(self, tmp_dir):
        _epic("E001", component="Dashbord")
        path = _summary()
        os.remove(".context/rhai-components.txt")
        result = check_strategy(SID, set_complete=True)
        assert result["errors"] == []
        assert any(s.startswith("component names") for s in result["skipped"])
        assert check_decomposition.main([SID, "--set-complete"]) == 0
        assert self._complete(path) is True


class TestWorkloadComponentList:
    """The component list is the one load_components() reads with no argument: the bound
    workload's planning.components.file (ADR 0166), else .context/rhai-components.txt."""

    @staticmethod
    def _bind(monkeypatch, components_file):
        monkeypatch.setattr(workload, "current_workload",
                            lambda: {"planning": {"components": {"file": components_file}}})

    def test_default_without_a_bound_workload(self, tmp_dir, monkeypatch):
        monkeypatch.setattr(workload, "current_workload", lambda: None)
        _strategy("# Strategy\n\n## Staff Engineer Input\n\nNo changes to KServe.\n")
        _epic("E001", component="Model Serving")  # not in .context/rhai-components.txt
        _epic("E002", component="KServe")         # excluded by the staff input
        _summary()
        errors = _errors(set_complete=True)
        _assert_error(errors, "INVALID", f"{SID}-E001", "'Model Serving'")
        _assert_error(errors, "rules out changing component 'KServe'", f"{SID}-E002")

    def test_bound_list_drives_the_component_gate_and_the_sme_check(self, tmp_dir, monkeypatch):
        with open("workload-components.txt", "w") as f:
            f.write("Dashboard\nModel Serving\n")
        self._bind(monkeypatch, "workload-components.txt")
        _strategy("# Strategy\n\n## Staff Engineer Input\n\nNo changes to Model Serving.\n")
        _epic("E001", component="KServe")         # canonical in .context, not in the bound list
        _epic("E002", component="Model Serving")  # excluded by the staff input
        _summary()
        errors = _errors(set_complete=True)
        _assert_error(errors, "INVALID", f"{SID}-E001", "'KServe'")
        _assert_error(errors, "rules out changing component 'Model Serving'", f"{SID}-E002")

    def test_a_missing_bound_list_skips_both_checks(self, tmp_dir, monkeypatch):
        # .context/rhai-components.txt exists, but the bound workload's list wins.
        self._bind(monkeypatch, "missing-components.txt")
        _epic("E001", component="Dashbord")
        _summary()
        result = check_strategy(SID, set_complete=True)
        assert result["errors"] == []
        assert result["skipped"] == ["component names (canonical component list not found)",
                                     "Staff Engineer Input exclusions "
                                     "(canonical component list not found)"]

    def test_an_unresolvable_bound_workload_stops_the_check(self, tmp_dir, monkeypatch):
        def fail_closed():
            raise SystemExit("workload: rhai-unknown is not in the registry")
        monkeypatch.setattr(workload, "current_workload", fail_closed)
        _epic("E001")
        path = _summary()
        with pytest.raises(SystemExit, match="not in the registry"):
            check_decomposition.main([SID, "--set-complete"])
        assert read_frontmatter(path)[0].get("decompose_complete") is not True
