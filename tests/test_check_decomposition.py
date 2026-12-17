#!/usr/bin/env python3
"""Tests for scripts/check_decomposition.py — structural checks before a decomposition is marked complete."""
import argparse
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from artifact_utils import read_frontmatter, write_frontmatter
import check_decomposition
from check_decomposition import (check_strategy, dependency_entry_problems, extract_sme_section,
                                 find_cycle, is_safety_critical, rule6_violations, rule19_status,
                                 sme_excluded_components)
import frontmatter

SID = "RHAISTRAT-9200"
DIR = "artifacts/epic-tasks"
COMPONENTS = ("Dashboard", "KServe", "Platform Operator", "Feature Store")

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

    def test_no_frontmatter(self, tmp_dir):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w") as f:
            f.write("# E002, no frontmatter fence\n")
        _assert_error(_errors(), f"No frontmatter found in {DIR}/{SID}-E002.md")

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

    def test_lower_case_letter_is_accepted(self, plan):
        _epic("BRANCH-A-E003", deps=["E001"], branch="a", gated_by=f"{SID}-E001")
        assert _errors() == []

    def test_gate_on_a_main_plan_implementation(self, plan):
        _epic("BRANCH-A-E003", deps=["E002"], branch="A", gated_by=f"{SID}-E002")
        _assert_error(_errors(), f"gated_by={SID}-E002, which is not a main-plan Investigation")

    def test_gate_on_a_branch_epic(self, plan):
        _epic("BRANCH-A-E003", deps=["E001"], branch="A", gated_by=f"{SID}-E001")
        _epic("BRANCH-A-E004", deps=["BRANCH-A-E003"], branch="A", gated_by=f"{SID}-BRANCH-A-E003")
        _assert_error(_errors(), f"gated_by={SID}-BRANCH-A-E003, which is not a main-plan Investigation")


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
        _strategy(SAFETY_STRATEGY)
        _epic("E001", type="Investigation")
        _epic("BRANCH-A-E002", type="Investigation", deps=["E001"], branch="A",
              gated_by=f"{SID}-E001")
        _epic("E003", deps=["E001"], gated_by=f"{SID}-E001")
        _assert_error(_errors(), "Rule 19")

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

    @pytest.mark.parametrize("gap,excluded", [(40, {"KServe"}), (41, set())])
    def test_window_after_the_phrase(self, gap, excluded):
        text = f"## Staff Engineer Input\n\nNo changes to{self._gap(gap)}KServe."
        assert check_decomposition.SME_WINDOW_AFTER == 40
        assert sme_excluded_components(text, COMPONENTS) == excluded

    @pytest.mark.parametrize("gap,excluded", [(60, {"KServe"}), (61, set())])
    def test_window_before_the_phrase(self, gap, excluded):
        text = f"## Staff Engineer Input\n\nKServe{self._gap(gap)}ruled out."
        assert check_decomposition.SME_WINDOW_BEFORE == 60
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
