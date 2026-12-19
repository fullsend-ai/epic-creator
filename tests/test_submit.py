#!/usr/bin/env python3
"""Tests for scripts/submit.py — epic submission to Jira."""
import json
import os
import subprocess
import sys
import urllib.error
from http.client import BadStatusLine, IncompleteRead
from unittest.mock import MagicMock, patch

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from submit import (
    _attach_branch_plans,
    _attach_frontmatter,
    _build_branch_plan_md,
    _build_description,
    _build_plan,
    _create_epics,
    _get_strat_assignee,
    _scan_branch_epics,
    _scan_epics,
    _check_review_passed,
    _enforce_review_gate,
    _find_submittable_strats,
    _create_dependency_links,
    _label_strategy,
    _load_valid_components,
    _verify_binding,
    validate_component,
    PRIORITY_MAP,
)
from artifact_utils import read_frontmatter
import submit as submit_module

PYTHON = sys.executable
SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "submit.py")
FM_SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts",
                         "frontmatter.py")


def _write(path, content):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def _run_fm(*args):
    result = subprocess.run(
        [PYTHON, FM_SCRIPT, *args],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, f"frontmatter.py failed: {result.stderr}"


def _run_submit(*args):
    """Use a temporary component file."""
    _write(".context/rhai-components.txt", "MLflow\nvLLM\nDocumentation\n")
    result = subprocess.run(
        [PYTHON, SCRIPT, *args],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, f"submit.py failed: {result.stderr}"
    return result


def _setup_strategy(strat_id="RHAISTRAT-9999", epic_count=2, review_pass=True,
                    review_score=12):
    """Create minimal strategy, epic, decomposition, and review artifacts."""
    # Decomposition summary
    _write(f"artifacts/epic-tasks/{strat_id}-decomposition.md",
           f"## Epic List\n\n| ID | Title |\n|---|---|\n")
    _run_fm("set", f"artifacts/epic-tasks/{strat_id}-decomposition.md",
            f"parent_strat={strat_id}", f"epic_count={epic_count}",
            "critical_path_length=1")

    # Review
    _write(f"artifacts/epic-reviews/{strat_id}-decomp-review.md",
           "## Review\n\nNo issues.\n")
    rec = "accept" if review_pass else "revise"
    _run_fm("set", f"artifacts/epic-reviews/{strat_id}-decomp-review.md",
            f"strat_id={strat_id}", f"score={review_score}",
            f"pass={'true' if review_pass else 'false'}",
            f"recommendation={rec}", "issues=[]")

    # Epic files
    for i in range(1, epic_count + 1):
        eid = f"{strat_id}-E{i:03d}"
        deps = f"dependencies={strat_id}-E{i-1:03d}" if i > 1 else ""
        body = (f"## Title\n\nTest Epic {i}\n\n"
                f"## Description\n\nEpic {i} for testing.\n\n"
                f"## Scope\n\n- Change A\n")
        _write(f"artifacts/epic-tasks/{eid}.md", body)
        fm_args = [
            "set", f"artifacts/epic-tasks/{eid}.md",
            f"epic_id={eid}", f"title=Test Epic {i}",
            f"parent_strat={strat_id}",
            "component=test-component", "team=Test Team",
            "type=Implementation", f"priority=P{min(i-1, 2)}",
        ]
        if deps:
            fm_args.append(deps)
        _run_fm(*fm_args)


@pytest.fixture
def tmp_dir(tmp_path):
    orig = os.getcwd()
    os.chdir(tmp_path)
    yield tmp_path
    os.chdir(orig)


class TestPriorityMap:
    def test_p0_maps_to_critical(self):
        assert PRIORITY_MAP["P0"] == "Critical"

    def test_p1_maps_to_major(self):
        assert PRIORITY_MAP["P1"] == "Major"

    def test_p2_maps_to_minor(self):
        assert PRIORITY_MAP["P2"] == "Minor"


class TestComponentValidation:
    def test_valid_component_passes(self):
        components = {"MLflow", "vLLM", "Documentation"}
        assert validate_component("MLflow", components) == "MLflow"

    def test_invalid_component_returns_none(self):
        components = {"MLflow", "vLLM", "Documentation"}
        assert validate_component("MLflow (AI Gateway)", components) is None

    def test_empty_component_returns_none(self):
        components = {"MLflow", "vLLM"}
        assert validate_component("", components) is None

    def test_empty_valid_set_returns_none(self):
        assert validate_component("MLflow", set()) is None

    def test_load_components_from_file(self, tmp_path):
        comp_file = tmp_path / "components.txt"
        comp_file.write_text("MLflow\nvLLM\nDocumentation\n")
        from unittest.mock import patch
        with patch("submit.COMPONENTS_PATH", str(comp_file)):
            result = _load_valid_components()
        assert result == {"MLflow", "vLLM", "Documentation"}

    def test_load_components_missing_file(self, tmp_path):
        from unittest.mock import patch
        with patch("submit.COMPONENTS_PATH", str(tmp_path / "nope.txt")):
            result = _load_valid_components()
        assert result is None


class TestBuildDescription:
    def test_strips_title_section(self):
        body = "## Title\n\nMy Title\n\n## Description\n\nContent here."
        result = _build_description(body)
        assert "My Title" not in result
        assert "## Description" in result
        assert "Content here." in result

    def test_preserves_other_sections(self):
        body = ("## Title\n\nT\n\n## Description\n\nD\n\n"
                "## Scope\n\n- Item\n")
        result = _build_description(body)
        assert "## Description" in result
        assert "## Scope" in result
        assert "- Item" in result


class TestScanEpics:
    def test_finds_epic_files(self, tmp_dir):
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        assert len(epics) == 2
        assert epics[0][1]["epic_id"] == "RHAISTRAT-9999-E001"
        assert epics[1][1]["epic_id"] == "RHAISTRAT-9999-E002"

    def test_returns_empty_for_missing_strat(self, tmp_dir):
        os.makedirs("artifacts/epic-tasks", exist_ok=True)
        assert _scan_epics("artifacts", "RHAISTRAT-0000") == []

    def test_skips_decomposition_files(self, tmp_dir):
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        epic_ids = [e[1]["epic_id"] for e in epics]
        assert not any("decomposition" in eid for eid in epic_ids)


class TestCheckReviewPassed:
    def test_passing_review(self, tmp_dir):
        _setup_strategy(review_pass=True, review_score=12)
        passed, data = _check_review_passed("artifacts", "RHAISTRAT-9999")
        assert passed is True
        assert data["score"] == 12

    def test_failing_review(self, tmp_dir):
        _setup_strategy(review_pass=False, review_score=5)
        passed, data = _check_review_passed("artifacts", "RHAISTRAT-9999")
        assert passed is False

    def test_missing_review(self, tmp_dir):
        os.makedirs("artifacts/epic-reviews", exist_ok=True)
        passed, data = _check_review_passed("artifacts", "RHAISTRAT-0000")
        assert passed is False
        assert data is None


class TestFindSubmittableStrats:
    def test_finds_strategies_with_decompositions(self, tmp_dir):
        _setup_strategy("RHAISTRAT-1001")
        _setup_strategy("RHAISTRAT-1002")
        strats = _find_submittable_strats("artifacts")
        assert "RHAISTRAT-1001" in strats
        assert "RHAISTRAT-1002" in strats

    def test_returns_empty_without_decompositions(self, tmp_dir):
        os.makedirs("artifacts/epic-tasks", exist_ok=True)
        assert _find_submittable_strats("artifacts") == []


class TestLabels:
    """Verify label generation in _build_plan."""

    def test_all_labels_prefixed(self, tmp_dir):
        _setup_strategy(epic_count=1)
        # Set optional fields that generate labels
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "type=Investigation",
                "implementation_type=docs-authoring",
                "ai_implementability=High",
                "ai_implementability_score=7")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        for label in plan[0]["labels"]:
            assert label.startswith("epic-creator-"), \
                f"Label {label!r} missing epic-creator- prefix"

    def test_investigation_label(self, tmp_dir):
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "type=Investigation")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        assert "epic-creator-investigation" in plan[0]["labels"]

    def test_impl_type_label(self, tmp_dir):
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "implementation_type=docs-authoring")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        assert "epic-creator-impl-docs-authoring" in plan[0]["labels"]

    def test_ai_impl_label(self, tmp_dir):
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "ai_implementability=High",
                "ai_implementability_score=7")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        assert "epic-creator-ai-impl-high" in plan[0]["labels"]

    def test_no_ai_impl_label_when_absent(self, tmp_dir):
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        assert not any("ai-impl" in label for label in plan[0]["labels"])

    def test_needs_component_label(self, tmp_dir):
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        # No valid components → needs-component flag
        plan = _build_plan(epics, {"SomeOtherComponent"})
        assert "epic-creator-needs-component" in plan[0]["labels"]

    def test_valid_component_no_needs_label(self, tmp_dir):
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, {"test-component"})
        assert "epic-creator-needs-component" not in plan[0]["labels"]

    def test_no_needs_component_when_cache_unavailable(self, tmp_dir):
        """When component cache is None (missing file), pass through
        the frontmatter component without adding needs-component."""
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, None)
        assert "epic-creator-needs-component" not in plan[0]["labels"]
        assert plan[0]["component"] == "test-component"

    def test_explicit_needs_component_leaves_component_unset(self, tmp_dir):
        """needs_component=true is the explicit no-suitable-component
        path: no Jira component, needs-component label."""
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "component=Quantum Billing Portal", "needs_component=true")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, {"test-component"})
        assert plan[0]["component"] is None
        assert plan[0]["raw_component"] == "Quantum Billing Portal"
        assert "epic-creator-needs-component" in plan[0]["labels"]

    def test_explicit_needs_component_without_cache(self, tmp_dir):
        """The explicit flag is honored even when the component list is
        unavailable."""
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "needs_component=true")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, None)
        assert plan[0]["component"] is None
        assert "epic-creator-needs-component" in plan[0]["labels"]

    def test_needs_component_with_canonical_component_keeps_it(
            self, tmp_dir, capsys):
        """A flagged epic whose component is canonical keeps the component
        (and gets no needs-component label); submit.py warns."""
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "needs_component=true")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, {"test-component"})
        assert plan[0]["component"] == "test-component"
        assert "epic-creator-needs-component" not in plan[0]["labels"]
        assert "needs_component=true" in capsys.readouterr().err

    def test_non_bool_needs_component_skips_epic(self, tmp_dir, capsys):
        """A hand-written non-bool flag fails schema validation, so the
        epic is skipped with a warning rather than submitted."""
        _setup_strategy(epic_count=1)
        path = "artifacts/epic-tasks/RHAISTRAT-9999-E001.md"
        _run_fm("set", path, "needs_component=true")
        with open(path) as f:
            text = f.read()
        assert "needs_component: true" in text
        with open(path, "w") as f:
            f.write(text.replace("needs_component: true",
                                 "needs_component: maybe", 1))
        assert _scan_epics("artifacts", "RHAISTRAT-9999") == []
        assert "Skipping" in capsys.readouterr().err

    def test_needs_component_false_keeps_valid_component(self, tmp_dir):
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "needs_component=false")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, {"test-component"})
        assert plan[0]["component"] == "test-component"
        assert "epic-creator-needs-component" not in plan[0]["labels"]


class TestBuildPlan:
    def test_includes_jira_key_from_frontmatter(self, tmp_dir):
        _setup_strategy()
        # Set jira_key on first epic
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "jira_key=RHAI-100")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        assert plan[0]["jira_key"] == "RHAI-100"
        assert plan[1]["jira_key"] is None

    def test_plan_without_jira_keys(self, tmp_dir):
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        assert all(e["jira_key"] is None for e in plan)


class TestCreateEpics:
    """Test _create_epics with mocked Jira API."""

    def test_skips_already_created(self, tmp_dir):
        from unittest.mock import patch, MagicMock
        _setup_strategy()
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "jira_key=RHAI-100")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())

        call_count = 0

        def mock_create(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return "RHAI-200"

        with patch("submit.create_issue", side_effect=mock_create), \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")

        # Only E002 should be created (E001 already has jira_key)
        assert call_count == 1
        assert errors == 0
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-100"
        assert id_map["RHAISTRAT-9999-E002"] == "RHAI-200"

    def test_writes_jira_key_to_frontmatter(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())

        with patch("submit.create_issue", return_value="RHAI-500"), \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")

        # Verify jira_key persisted in frontmatter
        data, _ = read_frontmatter(
            "artifacts/epic-tasks/RHAISTRAT-9999-E001.md")
        assert data["jira_key"] == "RHAI-500"

    def test_disables_transient_retries_for_epic_creation(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())

        with patch("submit.create_issue", return_value="RHAI-500") as mock_ci, \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")

        assert mock_ci.call_args.kwargs["retry_ambiguous"] is False

    def test_stops_on_first_failure(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy(epic_count=3)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())

        call_count = 0

        def mock_create(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise RuntimeError("API error")
            return f"RHAI-{100 + call_count}"

        with patch("submit.create_issue", side_effect=mock_create), \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")

        # Should have tried 2 (first succeeds, second fails, third skipped)
        assert call_count == 2
        assert errors == 1
        assert "RHAISTRAT-9999-E001" in id_map
        assert "RHAISTRAT-9999-E002" not in id_map
        assert "RHAISTRAT-9999-E003" not in id_map

    def test_resume_after_failure(self, tmp_dir):
        """Simulate re-run after a partial failure."""
        from unittest.mock import patch
        _setup_strategy(epic_count=2)

        # Simulate first run: E001 was created, E002 failed
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "jira_key=RHAI-100")

        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())

        with patch("submit.create_issue", return_value="RHAI-200"), \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")

        assert errors == 0
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-100"  # from prior run
        assert id_map["RHAISTRAT-9999-E002"] == "RHAI-200"  # newly created

        # Verify E002's jira_key is now in frontmatter
        data, _ = read_frontmatter(
            "artifacts/epic-tasks/RHAISTRAT-9999-E002.md")
        assert data["jira_key"] == "RHAI-200"


class TestAttachFrontmatter:
    """Verify frontmatter YAML is attached to Jira epics."""

    def test_attaches_yaml_for_each_epic(self, tmp_dir):
        from unittest.mock import patch, call
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        id_to_jira_key = {
            "RHAISTRAT-9999-E001": "RHAI-100",
            "RHAISTRAT-9999-E002": "RHAI-200",
        }

        with patch("submit.add_attachment") as mock_attach, \
             patch("submit._get_existing_attachments", return_value={}):
            errors = _attach_frontmatter("s", "u", "t", plan, id_to_jira_key)

        assert errors == 0
        assert mock_attach.call_count == 2
        filenames = [c.args[4] for c in mock_attach.call_args_list]
        assert "RHAI-100-frontmatter.yaml" in filenames
        assert "RHAI-200-frontmatter.yaml" in filenames

    def test_yaml_contains_frontmatter_fields(self, tmp_dir):
        import yaml as _yaml
        from unittest.mock import patch
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "type=Investigation",
                "ai_implementability=High",
                "ai_implementability_score=7")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        id_to_jira_key = {"RHAISTRAT-9999-E001": "RHAI-100"}

        captured_content = {}

        def capture_attach(_s, _u, _t, key, filename, content):
            captured_content[filename] = content

        with patch("submit.add_attachment", side_effect=capture_attach), \
             patch("submit._get_existing_attachments", return_value={}):
            _attach_frontmatter("s", "u", "t", plan, id_to_jira_key)

        yaml_str = captured_content["RHAI-100-frontmatter.yaml"]
        data = _yaml.safe_load(yaml_str)
        assert data["epic_id"] == "RHAISTRAT-9999-E001"
        assert data["type"] == "Investigation"
        assert data["ai_implementability"] == "High"

    def test_replaces_existing_attachment(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        id_to_jira_key = {"RHAISTRAT-9999-E001": "RHAI-100"}

        with patch("submit.add_attachment") as mock_attach, \
             patch("submit.delete_attachment") as mock_delete, \
             patch("submit._get_existing_attachments",
                   return_value={"RHAI-100-frontmatter.yaml": "att-99"}):
            errors = _attach_frontmatter("s", "u", "t", plan, id_to_jira_key)

        assert errors == 0
        # Old attachment deleted, new one uploaded
        mock_delete.assert_called_once_with("s", "u", "t", "att-99")
        assert mock_attach.call_count == 1

    def test_skips_epics_not_in_jira(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        # Only E001 was created in Jira
        id_to_jira_key = {"RHAISTRAT-9999-E001": "RHAI-100"}

        with patch("submit.add_attachment") as mock_attach, \
             patch("submit._get_existing_attachments", return_value={}):
            errors = _attach_frontmatter("s", "u", "t", plan, id_to_jira_key)

        assert errors == 0
        assert mock_attach.call_count == 1

    def test_counts_errors_on_failure(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())
        id_to_jira_key = {
            "RHAISTRAT-9999-E001": "RHAI-100",
            "RHAISTRAT-9999-E002": "RHAI-200",
        }

        call_count = 0

        def fail_second(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise RuntimeError("upload failed")

        with patch("submit.add_attachment", side_effect=fail_second), \
             patch("submit._get_existing_attachments", return_value={}):
            errors = _attach_frontmatter("s", "u", "t", plan, id_to_jira_key)

        assert errors == 1
        assert call_count == 2


def _setup_branch_epics(strat_id="RHAISTRAT-9999",
                        investigation_id="RHAISTRAT-9999-E001"):
    """Create branch epic artifact files for conditional decomposition."""
    for branch, count in [("A", 1), ("B", 2)]:
        for i in range(1, count + 1):
            eid = f"{strat_id}-BRANCH-{branch}-E{i + 2:03d}"
            body = (f"## Title\n\nBranch {branch} Epic {i}\n\n"
                    f"## Description\n\nConditional epic.\n")
            _write(f"artifacts/epic-tasks/{eid}.md", body)
            _run_fm("set", f"artifacts/epic-tasks/{eid}.md",
                    f"epic_id={eid}",
                    f"title=Branch {branch} Epic {i}",
                    f"parent_strat={strat_id}",
                    "component=test-component", "team=Test Team",
                    "type=Implementation", "priority=P1",
                    f"branch={branch}",
                    f"gated_by={investigation_id}")


class TestBranchPlans:
    """Verify conditional branch plan scanning and attachment."""

    def test_scan_finds_branch_files(self, tmp_dir):
        _setup_strategy()
        _setup_branch_epics()
        branches = _scan_branch_epics("artifacts", "RHAISTRAT-9999")
        assert len(branches) == 2
        assert ("A", "RHAISTRAT-9999-E001") in branches
        assert ("B", "RHAISTRAT-9999-E001") in branches
        assert len(branches[("A", "RHAISTRAT-9999-E001")]) == 1
        assert len(branches[("B", "RHAISTRAT-9999-E001")]) == 2

    def test_scan_returns_empty_without_branches(self, tmp_dir):
        _setup_strategy()
        branches = _scan_branch_epics("artifacts", "RHAISTRAT-9999")
        assert branches == {}

    def test_build_branch_plan_md_contains_frontmatter(self, tmp_dir):
        _setup_strategy()
        _setup_branch_epics()
        branches = _scan_branch_epics("artifacts", "RHAISTRAT-9999")
        epics = branches[("B", "RHAISTRAT-9999-E001")]
        md = _build_branch_plan_md(epics)
        assert "RHAISTRAT-9999-BRANCH-B-E003" in md
        assert "RHAISTRAT-9999-BRANCH-B-E004" in md
        assert "gated_by:" in md
        assert "## Description" in md

    def test_attach_to_investigation_epic(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy()
        _setup_branch_epics()
        id_to_jira_key = {"RHAISTRAT-9999-E001": "RHAI-100"}

        with patch("submit.add_attachment") as mock_attach, \
             patch("submit._get_existing_attachments", return_value={}):
            errors = _attach_branch_plans(
                "s", "u", "t", "artifacts", "RHAISTRAT-9999",
                id_to_jira_key)

        assert errors == 0
        assert mock_attach.call_count == 2
        calls = {c.args[4]: c.args[3] for c in mock_attach.call_args_list}
        assert "RHAI-100-branch-a-plan.md" in calls
        assert "RHAI-100-branch-b-plan.md" in calls
        # Both attached to the investigation epic
        assert calls["RHAI-100-branch-a-plan.md"] == "RHAI-100"
        assert calls["RHAI-100-branch-b-plan.md"] == "RHAI-100"

    def test_skips_when_investigation_not_in_jira(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy()
        _setup_branch_epics()
        # Investigation epic not in jira map
        id_to_jira_key = {"RHAISTRAT-9999-E002": "RHAI-200"}

        with patch("submit.add_attachment") as mock_attach, \
             patch("submit._get_existing_attachments", return_value={}):
            errors = _attach_branch_plans(
                "s", "u", "t", "artifacts", "RHAISTRAT-9999",
                id_to_jira_key)

        assert errors == 0
        assert mock_attach.call_count == 0

    def test_counts_errors_on_failure(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy()
        _setup_branch_epics()
        id_to_jira_key = {"RHAISTRAT-9999-E001": "RHAI-100"}

        with patch("submit.add_attachment",
                   side_effect=RuntimeError("upload failed")), \
             patch("submit._get_existing_attachments", return_value={}):
            errors = _attach_branch_plans(
                "s", "u", "t", "artifacts", "RHAISTRAT-9999",
                id_to_jira_key)

        assert errors == 2  # one per branch


class TestGetStratAssignee:
    """Test _get_strat_assignee fetches assignee from strategy issue."""

    def test_returns_account_id(self):
        from unittest.mock import patch
        mock_issue = {
            "fields": {
                "assignee": {
                    "accountId": "abc123",
                    "displayName": "Jane Doe",
                }
            }
        }
        with patch("submit.get_issue", return_value=mock_issue):
            result = _get_strat_assignee("s", "u", "t", "RHAISTRAT-100")
        assert result == "abc123"

    def test_returns_none_when_unassigned(self):
        from unittest.mock import patch
        mock_issue = {"fields": {"assignee": None}}
        with patch("submit.get_issue", return_value=mock_issue):
            result = _get_strat_assignee("s", "u", "t", "RHAISTRAT-100")
        assert result is None

    def test_returns_none_on_api_error(self):
        from unittest.mock import patch
        with patch("submit.get_issue", side_effect=RuntimeError("timeout")):
            result = _get_strat_assignee("s", "u", "t", "RHAISTRAT-100")
        assert result is None


class TestCreateEpicsAssignee:
    """Test that _create_epics passes assignee_id to create_issue."""

    def test_passes_assignee_id(self, tmp_dir):
        from unittest.mock import patch, call
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())

        with patch("submit.create_issue", return_value="RHAI-500") as mock_ci, \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999",
                          assignee_id="user-abc")

        assert mock_ci.call_count == 1
        assert mock_ci.call_args.kwargs["assignee_id"] == "user-abc"

    def test_no_assignee_when_none(self, tmp_dir):
        from unittest.mock import patch
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        plan = _build_plan(epics, set())

        with patch("submit.create_issue", return_value="RHAI-500") as mock_ci, \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")

        assert mock_ci.call_args.kwargs.get("assignee_id") is None


@pytest.fixture
def submission_boundaries(monkeypatch):
    """Keep real plan/creation logic, but stub every network and write boundary."""
    mutations = {}
    for name, result in (
        ("create_issue", "RHAI-9003"),
        ("_create_dependency_links", 0),
        ("_attach_frontmatter", 0),
        ("_attach_branch_plans", 0),
        ("_label_strategy", True),
    ):
        mutations[name] = MagicMock(return_value=result)
        monkeypatch.setattr(submit_module, name, mutations[name])

    strategy = {"key": "RHAISTRAT-9999", "fields": {
        "issuelinks": [], "assignee": None,
    }}
    get_issue = MagicMock(return_value=strategy)
    monkeypatch.setattr(submit_module, "get_issue", get_issue)

    def no_network(*args, **kwargs):
        raise AssertionError("Submission safety tests must not access the network")

    monkeypatch.setattr("urllib.request.urlopen", no_network)
    return mutations, get_issue


class TestSubmissionSafety:
    def _plan(self, epic_count=1):
        _setup_strategy(epic_count=epic_count)
        return _build_plan(_scan_epics("artifacts", "RHAISTRAT-9999"), set())

    def _assert_no_writes(self, boundaries):
        for mutation in boundaries[0].values():
            mutation.assert_not_called()

    @pytest.mark.parametrize("page", [
        {"issues": [{"key": "RHAISTRAT-9999"}, {"key": "RHOAIENG-9002"}],
         "isLast": True},
        {"issues": [], "isLast": True},
        {"issues": [{"key": "RHAISTRAT-9999"}], "isLast": False,
         "nextPageToken": "more-results"},
    ])
    def test_existing_or_inconclusive_work_blocks_all_writes(
            self, tmp_dir, submission_boundaries, page):
        plan = self._plan()
        with patch("jira_utils.api_call_with_retry", side_effect=[
            {"accountId": "test-account", "active": True}, page,
        ]):
            assert submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (0, 1)

        self._assert_no_writes(submission_boundaries)
        data, _ = read_frontmatter(plan[0]["path"])
        assert not data.get("jira_key")

    def test_failed_auth_blocks_even_partial_resume(
            self, tmp_dir, submission_boundaries, capsys):
        plan = self._plan(epic_count=2)
        plan[0]["jira_key"] = "RHAI-9002"
        failure = urllib.error.HTTPError("https://jira.example.com", 401,
                                         "Unauthorized", {}, None)
        with patch("jira_utils.api_call_with_retry", side_effect=failure):
            assert submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (0, 1)
        self._assert_no_writes(submission_boundaries)
        submission_boundaries[1].assert_not_called()
        output = capsys.readouterr().err
        assert "Submission blocked for RHAISTRAT-9999" in output
        assert "No Jira writes were made for RHAISTRAT-9999 in this attempt." in output
        assert "Preserve the original artifacts and recorded jira_key values" in output

    @pytest.mark.parametrize("answer", [
        None,
        {"key": "RHAISTRAT-9000", "fields": {"issuelinks": []}},
        {"key": "RHAISTRAT-9999", "fields": {}},
        urllib.error.HTTPError("https://jira.example.com", 403,
                               "Forbidden", {}, None),
        BadStatusLine("invalid status"),
        IncompleteRead(b"partial"),
    ])
    def test_unverified_strategy_blocks_all_writes(
            self, tmp_dir, submission_boundaries, answer):
        plan = self._plan()
        if isinstance(answer, Exception):
            submission_boundaries[1].side_effect = answer
        else:
            submission_boundaries[1].return_value = answer
        with patch("submit.verify_jira_auth"):
            assert submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (0, 1)
        self._assert_no_writes(submission_boundaries)

    def test_verified_fresh_plan_creates_epic_and_records_key(
            self, tmp_dir, submission_boundaries):
        plan = self._plan()
        with patch("jira_utils.api_call_with_retry", side_effect=[
            {"accountId": "test-account", "active": True},
            {"issues": [{"key": "RHAISTRAT-9999"}], "isLast": True},
        ]):
            assert submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (1, 0)

        submission_boundaries[0]["create_issue"].assert_called_once()
        data, _ = read_frontmatter(plan[0]["path"])
        assert data["jira_key"] == "RHAI-9003"

    @pytest.mark.parametrize("issue_type,created", [("Epic", 0), ("Outcome", 1)])
    def test_fresh_submission_uses_actual_type_of_incorporated_issue(
            self, tmp_dir, submission_boundaries, issue_type, created):
        plan = self._plan()
        submission_boundaries[1].return_value["fields"]["issuelinks"] = [{
            "type": {"name": "Incorporates"},
            "outwardIssue": {"key": "RHAI-9002", "fields": {
                "issuetype": {"name": issue_type},
            }},
        }]
        responses = [{"accountId": "test-account", "active": True}]
        if created:
            responses.append({"issues": [{"key": "RHAISTRAT-9999"}], "isLast": True})
        with patch("jira_utils.api_call_with_retry", side_effect=responses):
            result = submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False)
        assert result == ((1, 0) if created else (0, 1))
        if created:
            submission_boundaries[0]["create_issue"].assert_called_once()
        else:
            self._assert_no_writes(submission_boundaries)

    def test_unresolved_incorporated_issue_blocks_fresh_submission(
            self, tmp_dir, submission_boundaries, capsys):
        plan = self._plan()
        submission_boundaries[1].return_value["fields"]["issuelinks"] = [{
            "type": {"name": "Incorporates"}, "outwardIssue": {"key": "RHAI-9002"},
        }]
        with patch("submit.verify_jira_auth"), \
             patch("jira_utils.get_issue", return_value={"fields": {}}) as lookup:
            assert submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (0, 1)
        lookup.assert_called_once_with("s", "u", "t", "RHAI-9002", fields=["issuetype"])
        self._assert_no_writes(submission_boundaries)
        assert "RHAI-9002" in capsys.readouterr().err

    def test_partial_resume_keeps_recorded_epic_and_creates_only_missing_one(
            self, tmp_dir, submission_boundaries):
        _setup_strategy(epic_count=2)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "jira_key=RHAI-9002")
        plan = _build_plan(_scan_epics("artifacts", "RHAISTRAT-9999"), set())
        with patch("jira_utils.api_call_with_retry", return_value={
            "accountId": "test-account", "active": True,
        }) as reads, patch("submit.has_existing_epics") as child_check:
            assert submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (1, 0)

        reads.assert_called_once_with("s", "/myself", "u", "t")
        child_check.assert_not_called()
        submission_boundaries[0]["create_issue"].assert_called_once()
        first, _ = read_frontmatter(plan[0]["path"])
        second, _ = read_frontmatter(plan[1]["path"])
        assert first["jira_key"] == "RHAI-9002"
        assert second["jira_key"] == "RHAI-9003"

    def test_dry_run_performs_no_jira_reads_or_writes(
            self, tmp_dir, submission_boundaries):
        plan = self._plan()
        with patch("submit.verify_jira_auth") as auth, \
             patch("submit.has_existing_epics") as child_check, \
             patch("jira_utils.api_call_with_retry") as reads:
            assert submit_module._submit_strategy(
                None, None, None, "RHAISTRAT-9999", plan, True) == (1, 0)
        auth.assert_not_called()
        child_check.assert_not_called()
        reads.assert_not_called()
        submission_boundaries[1].assert_not_called()
        self._assert_no_writes(submission_boundaries)

    @pytest.mark.parametrize("result,reason,recovery", [
        ({"issues": [], "isLast": True}, "empty or incomplete",
         "retry the same submission with its checks enabled"),
        ({"issues": [{"key": "RHAISTRAT-9999"}, {"key": "RHOAIENG-9002"}],
          "isLast": True}, "already has linked epics",
         "Review the existing epics instead of submitting a fresh breakdown"),
    ])
    def test_cli_explains_why_submission_is_blocked_and_how_to_recover(
            self, tmp_dir, submission_boundaries, capsys, result, reason, recovery):
        self._plan()
        with patch.object(sys, "argv", [SCRIPT, "RHAISTRAT-9999"]), \
             patch("submit.require_env", return_value=("s", "u", "t")), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"accountId": "test-account", "active": True},
                 result,
             ]):
            with pytest.raises(SystemExit) as failure:
                submit_module.main()
        assert failure.value.code == 1
        self._assert_no_writes(submission_boundaries)
        output = capsys.readouterr().err
        assert "Submission blocked for RHAISTRAT-9999" in output
        assert reason in output
        assert "No Jira writes were made for RHAISTRAT-9999 in this attempt." in output
        assert recovery in output
        assert "original artifacts" in output
        assert "recorded jira_key values" in output

    def test_failure_message_does_not_deny_writes_for_an_earlier_strategy(
            self, tmp_dir, submission_boundaries, capsys):
        _setup_strategy("RHAISTRAT-9998", epic_count=1)
        self._plan()
        submission_boundaries[1].side_effect = lambda server, user, token, key, **kwargs: {
            "key": key, "fields": {"issuelinks": [], "assignee": None},
        }
        auth_error = urllib.error.HTTPError("https://jira.example.com", 401,
                                            "Unauthorized", {}, None)
        with patch.object(sys, "argv", [SCRIPT, "RHAISTRAT-9998", "RHAISTRAT-9999"]), \
             patch("submit.require_env", return_value=("s", "u", "t")), \
             patch("jira_utils.api_call_with_retry", side_effect=[
                 {"accountId": "test-account", "active": True},
                 {"issues": [{"key": "RHAISTRAT-9998"}], "isLast": True},
                 auth_error,
             ]):
            with pytest.raises(SystemExit) as failure:
                submit_module.main()

        assert failure.value.code == 1
        submission_boundaries[0]["create_issue"].assert_called_once()
        output = capsys.readouterr()
        assert "1 epics created" in output.out
        assert "No Jira writes were made for RHAISTRAT-9999 in this attempt." in output.err
        assert "No Jira writes were made for RHAISTRAT-9998" not in output.err
        assert "HTTP 401" in output.err


class TestDryRun:
    """End-to-end dry-run tests via the CLI."""

    def test_dry_run_creates_plan(self, tmp_dir):
        _setup_strategy()
        result = _run_submit("--dry-run", "RHAISTRAT-9999")
        assert "RHAISTRAT-9999-E001" in result.stdout
        assert "RHAISTRAT-9999-E002" in result.stdout
        assert "DRY RUN" in result.stdout
        assert "2 epics created" in result.stdout

    def test_dry_run_skips_failing_review(self, tmp_dir):
        _setup_strategy(review_pass=False, review_score=5)
        result = _run_submit("--dry-run", "RHAISTRAT-9999")
        assert "SKIP" in result.stdout
        assert "1 strategies skipped" in result.stdout

    def test_dry_run_shows_priority_mapping(self, tmp_dir):
        _setup_strategy()
        result = _run_submit("--dry-run", "RHAISTRAT-9999")
        assert "Critical" in result.stdout  # P0

    def test_dry_run_shows_dependencies(self, tmp_dir):
        _setup_strategy()
        result = _run_submit("--dry-run", "RHAISTRAT-9999")
        assert "blocked by" in result.stdout

    def test_dry_run_shows_component_warning(self, tmp_dir):
        _setup_strategy()
        result = _run_submit("--dry-run", "RHAISTRAT-9999")
        # Component shows in parens because no mapping exists
        assert "(test-component)" in result.stdout
        assert "not in RHAI component list" in result.stderr

    def test_dry_run_all(self, tmp_dir):
        _setup_strategy("RHAISTRAT-1001")
        _setup_strategy("RHAISTRAT-1002")
        result = _run_submit("--dry-run", "--all")
        assert "RHAISTRAT-1001" in result.stdout
        assert "RHAISTRAT-1002" in result.stdout

    def test_all_with_no_decompositions_succeeds(self, tmp_dir):
        os.makedirs("artifacts/epic-tasks")
        result = _run_submit("--dry-run", "--all")
        assert result.returncode == 0
        assert "No decompositions found" in result.stdout

    def test_all_with_missing_artifacts_dir_fails(self, tmp_dir):
        result = subprocess.run(
            [PYTHON, SCRIPT, "--dry-run", "--all",
             "--artifacts-dir", "does-not-exist"],
            capture_output=True, text=True,
        )
        assert result.returncode == 1
        assert "is not a directory" in result.stderr

    def test_dry_run_labels(self, tmp_dir):
        _setup_strategy()
        result = _run_submit("--dry-run", "RHAISTRAT-9999")
        assert "epic-creator-auto-decomposed" in result.stdout

    def test_dry_run_shows_already_created(self, tmp_dir):
        _setup_strategy()
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "jira_key=RHAI-100")
        result = _run_submit("--dry-run", "RHAISTRAT-9999")
        assert "Already created" in result.stdout
        assert "RHAI-100" in result.stdout
        # Only E002 is pending
        assert "1 epics created" in result.stdout


class TestEnforceReviewGate:
    """ADR 0166 review gate — configured thresholds decide submission."""

    def _wl(self, pass_score=10):
        return {"id": "rhai-initiative",
                "_scoring": {"pass_score": pass_score, "zero_fails": True}}

    def test_no_workload_keeps_legacy_behavior(self):
        assert _enforce_review_gate(
            {"score": 3, "pass": True, "recommendation": "accept"},
            None) is None

    def test_score_below_pass_score_rejects(self):
        problem = _enforce_review_gate(
            {"score": 8, "pass": True, "recommendation": "accept"},
            self._wl())
        assert problem and "pass_score" in problem

    def test_score_meets_pass_score_passes(self):
        assert _enforce_review_gate(
            {"score": 10, "pass": True, "recommendation": "accept"},
            self._wl()) is None

    def test_missing_score_rejects_when_configured(self):
        problem = _enforce_review_gate(
            {"pass": True, "recommendation": "accept"}, self._wl())
        assert problem

    def test_inconsistent_pass_flag_rejects(self):
        problem = _enforce_review_gate(
            {"score": 12, "pass": False, "recommendation": "accept"},
            self._wl())
        assert problem

    def test_revise_recommendation_rejects(self):
        problem = _enforce_review_gate(
            {"score": 12, "pass": True, "recommendation": "revise"},
            self._wl())
        assert problem

    def test_workload_without_gate_config_defaults_to_ten(self):
        """A workload with no parsed scoring keeps the legacy threshold —
        a missing pass_score must not loosen the gate."""
        wl = {"id": "bare"}
        assert _enforce_review_gate(
            {"score": 10, "pass": True, "recommendation": "accept"},
            wl) is None
        assert _enforce_review_gate(
            {"score": 9, "pass": True, "recommendation": "accept"},
            wl) is not None


class TestWorkloadSubmissionResolution:
    """ADR 0166: submission values resolve from the bound workload."""

    WL = {
        "id": "test-workload",
        "source": {"processed_label": "wl-processed"},
        "submission": {
            "project": "TARGET",
            "issue_type": "Story",
            "parent": {"relation": "parent"},
            "dependency_link_type": "Depends",
            "labels": {
                "created": "wl-created",
                "investigation": "wl-inv",
                "implementation_prefix": "wl-impl-",
                "ai_prefix": "wl-ai-",
                "needs_component": "wl-needs",
            },
        },
        "planning": {"components": {"project": "TARGET",
                                    "file": "wl-components.txt"}},
    }

    def test_plan_labels_resolve_from_descriptor(self, tmp_dir):
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        with patch("submit._current_workload", return_value=self.WL):
            plan = _build_plan(epics, None)
        assert plan[0]["labels"] == ["wl-created"]

    def test_plan_labels_fallback_without_workload(self, tmp_dir):
        _setup_strategy()
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        with patch("submit._current_workload", return_value=None):
            plan = _build_plan(epics, None)
        assert plan[0]["labels"] == ["epic-creator-auto-created"]

    def test_create_uses_descriptor_project_and_type(self, tmp_dir):
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        with patch("submit._current_workload", return_value=self.WL):
            plan = _build_plan(epics, set())
            with patch("submit.create_issue", return_value="T-1") as ci, \
                 patch("submit.markdown_to_adf", return_value={}):
                _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")
        assert ci.call_args.kwargs["project"] == "TARGET"
        assert ci.call_args.kwargs["issue_type"] == "Story"

    def test_link_type_resolves_from_descriptor(self, tmp_dir):
        _setup_strategy(epic_count=2)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "dependencies=RHAISTRAT-9999-E002")
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        with patch("submit._current_workload", return_value=self.WL):
            plan = _build_plan(epics, None)
            with patch("submit.create_issue", return_value="T-1"), \
                 patch("submit.markdown_to_adf", return_value={}):
                id_map, _ = _create_epics("s", "u", "t", plan,
                                          "RHAISTRAT-9999")
            with patch("submit.create_issue_link") as link:
                _create_dependency_links("s", "u", "t", plan, id_map)
        assert link.call_args.kwargs["type_name"] == "Depends"

    def test_processed_label_resolves_from_descriptor(self, tmp_dir):
        with patch("submit._current_workload", return_value=self.WL), \
             patch("submit.add_labels") as add:
            _label_strategy("s", "u", "t", "RHAISTRAT-9999")
        assert add.call_args.args[4] == ["wl-processed"]

    def test_processed_label_fallback_without_workload(self, tmp_dir):
        with patch("submit._current_workload", return_value=None), \
             patch("submit.add_labels") as add:
            _label_strategy("s", "u", "t", "RHAISTRAT-9999")
        assert add.call_args.args[4] == ["epic-creator-auto-decomposed"]

    def test_label_only_no_post_label_jira_reads(self, tmp_dir):
        """Fingerprint model (qodo #13): freshness excludes this
        station's own labels, so labeling needs no post-write re-read
        and no re-anchoring — one Jira write, nothing else."""
        with patch("submit._current_workload", return_value=self.WL), \
             patch("submit.add_labels"), \
             patch("submit.get_issue") as gi:
            assert _label_strategy("s", "u", "t", "RHAISTRAT-9999",
                                   "artifacts") is True
        gi.assert_not_called()

    def test_components_path_resolves_from_descriptor(self, tmp_dir):
        with open("wl-components.txt", "w") as f:
            f.write("Comp A\n")
        with patch("submit._current_workload", return_value=self.WL):
            valid = _load_valid_components()
        assert valid == {"Comp A"}


class TestSubmitFailsClosed:
    def test_unresolvable_workload_rejects(self, tmp_dir, monkeypatch):
        """A requested-but-unloadable workload stops submission before
        any Jira write — never falls back to legacy constants."""
        import pathlib
        (pathlib.Path(".") / "tmp").mkdir(exist_ok=True)
        (pathlib.Path(".") / "tmp/pipeline-state.yaml").write_text(
            yaml.safe_dump({"workload_id": "no-such-workload"}))
        from submit import _current_workload
        with pytest.raises(SystemExit):
            _current_workload()


class TestVerifyBinding:
    """The pre-Jira-write binding check (ADR 0166)."""

    def _state(self, tmp_dir, **kw):
        os.makedirs("tmp", exist_ok=True)
        state = {"workload_id": "rhai-initiative", **kw}
        with open("tmp/pipeline-state.yaml", "w") as f:
            yaml.safe_dump(state, f)
        return state

    def test_no_state_file_passes(self, tmp_dir):
        _verify_binding()

    def test_changed_descriptor_refuses(self, tmp_dir):
        self._state(tmp_dir, workload_digest="0" * 64)
        with pytest.raises(SystemExit, match="binding changed"):
            _verify_binding()

    def test_unreadable_state_refuses(self, tmp_dir):
        os.makedirs("tmp", exist_ok=True)
        with open("tmp/pipeline-state.yaml", "w") as f:
            f.write("{{{")
        with pytest.raises(SystemExit, match="cannot read"):
            _verify_binding()

    def test_non_mapping_state_refuses(self, tmp_dir):
        os.makedirs("tmp", exist_ok=True)
        with open("tmp/pipeline-state.yaml", "w") as f:
            f.write("- just\n- a\n- list\n")
        with pytest.raises(SystemExit, match="not a mapping"):
            _verify_binding()

    def test_legacy_state_without_workload_passes(self, tmp_dir):
        os.makedirs("tmp", exist_ok=True)
        with open("tmp/pipeline-state.yaml", "w") as f:
            yaml.safe_dump({"phase": "DONE"}, f)
        _verify_binding()


class TestSourceWorkloadIdentity:
    """Under a bound workload, only strategies fetched under it submit."""

    def _strat(self, tmp_dir, wid=None):
        os.makedirs("artifacts/strat-tasks", exist_ok=True)
        fm = {"strat_id": "RHAISTRAT-9999", "title": "T"}
        if wid:
            fm["workload_id"] = wid
        with open("artifacts/strat-tasks/RHAISTRAT-9999.md", "w") as f:
            f.write("---\n" + yaml.dump(fm) + "---\nbody\n")

    def test_foreign_workload_source_skips(self, tmp_dir, capsys):
        _setup_strategy()
        self._strat(tmp_dir, "rhaistrat-strategy")
        wl = {"id": "rhai-initiative"}
        with patch("submit._current_workload", return_value=wl), \
             patch("sys.argv", ["submit.py", "--dry-run",
                                "RHAISTRAT-9999"]):
            from submit import main
            main()
        assert "fetched under rhaistrat-strategy" in capsys.readouterr().out

    def test_matching_workload_source_proceeds(self, tmp_dir, capsys):
        _setup_strategy()
        self._strat(tmp_dir, "rhai-initiative")
        wl = {"id": "rhai-initiative", "_scoring": {"pass_score": 10}}
        with patch("submit._current_workload", return_value=wl), \
             patch("sys.argv", ["submit.py", "--dry-run",
                                "RHAISTRAT-9999"]):
            from submit import main
            main()
        out = capsys.readouterr().out
        assert "fetched under" not in out
        assert "DRY RUN" in out


class TestLiveSourceRecheck:
    """ADR 0166: submission rechecks live source approval and content
    freshness by fingerint (strat-creator S1 pattern): recompute the
    digest of what fetch consumed — station-written labels excluded —
    and compare with the recorded one."""

    WL = {"id": "rhai-initiative",
          "source": {"ready_labels": ["strat-creator-human-sign-off"],
                     "content": "description",
                     "processed_label": "epic-creator-auto-decomposed"}}

    def _issue(self, description="The description text", labels=None):
        return {"key": "RHAISTRAT-9999", "fields": {
            "summary": "S", "description": description,
            "priority": {"name": "Major"}, "status": {"name": "Open"},
            "labels": labels if labels is not None else
            ["strat-creator-human-sign-off"],
            "issuelinks": [], "attachment": [],
        }}

    def _strat(self, tmp_dir, fingerprint):
        os.makedirs("artifacts/strat-tasks", exist_ok=True)
        fm = {"strat_id": "RHAISTRAT-9999", "title": "T",
              "workload_id": "rhai-initiative",
              "source_fingerprint": fingerprint}
        with open("artifacts/strat-tasks/RHAISTRAT-9999.md", "w") as f:
            f.write("---\n" + yaml.dump(fm) + "---\nbody\n")

    def _run(self, tmp_dir, live, capsys):
        from fetch_strategy import content_fingerprint
        _setup_strategy()
        self._strat(tmp_dir, content_fingerprint(
            live["fields"], "The description text", None, self.WL))
        wl = dict(self.WL, _scoring={"pass_score": 10})
        with patch("submit._current_workload", return_value=wl), \
             patch("submit.require_env", return_value=("s", "u", "t")), \
             patch("submit.get_issue", return_value=live), \
             patch("repository_resolution.repository_mode",
                   return_value=False), \
             patch("sys.argv", ["submit.py", "RHAISTRAT-9999"]):
            from submit import main
            main()
        return capsys.readouterr().out

    def test_removed_approval_label_skips(self, tmp_dir, capsys):
        out = self._run(tmp_dir, self._issue(
            labels=["something-else"]), capsys)
        assert "no longer carries approval labels" in out

    def test_changed_source_skips(self, tmp_dir, capsys):
        out = self._run(tmp_dir, self._issue(
            description="Edited after fetch"), capsys)
        assert "changed since fetch" in out

    def test_own_processed_label_does_not_trip_freshness(self, tmp_dir):
        """The qodo #13 core: our own label write is excluded from the
        digest — a strategy that gained the processed label since fetch
        is still fresh."""
        from fetch_strategy import content_fingerprint
        live = self._issue(labels=[
            "strat-creator-human-sign-off",
            "epic-creator-auto-decomposed"])
        fetch_fp = content_fingerprint(
            self._issue()["fields"], "The description text", None,
            self.WL)
        self._strat(tmp_dir, fetch_fp)
        from submit import _recheck_live_source
        with patch("submit.get_issue", return_value=live), \
             patch("repository_resolution.repository_mode",
                   return_value=False):
            assert _recheck_live_source(
                "s", "u", "t", "RHAISTRAT-9999", self.WL) is None

    def test_unchanged_source_proceeds(self, tmp_dir):
        from fetch_strategy import content_fingerprint
        live = self._issue()
        self._strat(tmp_dir, content_fingerprint(
            live["fields"], "The description text", None, self.WL))
        from submit import _recheck_live_source
        with patch("submit.get_issue", return_value=live), \
             patch("repository_resolution.repository_mode",
                   return_value=False):
            assert _recheck_live_source(
                "s", "u", "t", "RHAISTRAT-9999", self.WL) is None


class TestIntentJournal:
    """ADR 0166/0165: a pipeline-local, atomically persisted, locally
    locked intent journal — intent saved BEFORE creation, ambiguous
    outcomes reconciled before any retry (audit C41/C42)."""

    def _plan(self, epic_count=1):
        _setup_strategy(epic_count=epic_count)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        return _build_plan(epics, set())

    def test_intent_persisted_before_create_and_receipt_after(self, tmp_dir):
        plan = self._plan()
        order = []
        import submit as S
        orig_append = S._journal_append
        with patch("submit.create_issue", return_value="RHAI-501"), \
             patch("submit.markdown_to_adf", return_value={}):
            def spy_append(strat_id, record, *a, **k):
                order.append(record["stage"])
                orig_append(strat_id, record, *a, **k)
                if record["stage"] == "intent":
                    # at intent time, mock create succeeds and journal
                    # can prove the entry exists BEFORE the create
                    assert os.path.exists(
                        "artifacts/submission-journal/RHAISTRAT-9999.jsonl")
            with patch("submit._journal_append", side_effect=spy_append):
                _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")
        assert order == ["intent", "receipt"]

    def test_ambiguous_intent_adopts_existing_jira_issue(self, tmp_dir):
        """Crash between intent and create: the rerun searches, finds
        the made-it issue, adopts it — no second create, no orphan."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "2026-12-11T00:00:00Z"})
        with patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            with patch("jira_utils.search_issues_page", return_value=(
                    [{"key": "RHAI-42",
                      "fields": {"summary": plan[0]["title"],
                                 "parent": {"key": "RHAISTRAT-9999"},
                                 "project": {"key": S.TARGET_PROJECT}}}], None)):
                id_map, errors = _create_epics("s", "u", "t", plan,
                                               "RHAISTRAT-9999")
        create.assert_not_called()
        assert errors == 0
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-42"
        data, _ = read_frontmatter(
            "artifacts/epic-tasks/RHAISTRAT-9999-E001.md")
        assert data["jira_key"] == "RHAI-42"

    def test_ambiguous_intent_supersedes_then_creates(self, tmp_dir):
        """The search proves nothing matching is visible: the intent is
        superseded and the create proceeds (non-blind, as ever)."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "2026-12-11T00:00:00Z"})
        with patch("jira_utils.search_issues_page", return_value=(
                [{"key": "RHAISTRAT-9999"}], None)), \
             patch("submit.create_issue", return_value="RHAI-501") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        c.assert_called_once()
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-501"
        records = S._journal_read("RHAISTRAT-9999")
        stages = [r["stage"] for r in records]
        assert "supersede" in stages
        assert stages[-1] == "receipt"

    def test_receipted_intent_never_reconciles(self, tmp_dir):
        """A confirmed receipt is not ambiguity: no search, no adopt."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "epic_id": "RHAISTRAT-9999-E001",
            "title": plan[0]["title"], "project": S.TARGET_PROJECT,
            "ts": "t"})
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "ts": "t2"})
        with patch("jira_utils.search_issues_page") as search, \
             patch("submit.create_issue", return_value="RHAI-502"), \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")
        # search_issues_page is only used by reconcile: not called
        search.assert_not_called()

    def test_reconcile_pagination_cycle_fails_closed(self, tmp_dir):
        """AISDLC-991 WI-10 (danmacpherson Low): a repeated page token
        must not spin the reconcile loop forever — the fetch side's
        seen_tokens guard, mirrored here."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "t"})
        with patch("jira_utils.search_issues_page", return_value=(
                [{"key": "X",
                  "fields": {"summary": "irrelevant"}}], "same-token")), \
             patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        create.assert_not_called()
        assert errors == 1

    def test_reconcile_jql_quotes_project_literal(self, tmp_dir):
        """AISDLC-991 WI-11: the reconcile JQL quotes the project value —
        descriptor submission.project is schema-minimal, so a value with
        a space or quote must not change the query's shape."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": 'MY PROJ "X"', "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "t"})
        with patch("jira_utils.search_issues_page",
                   return_value=([], None)) as search, \
             patch("submit.create_issue", return_value="RHAI-888") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")
        jql = search.call_args[0][3]
        assert 'project = "MY PROJ \\"X\\""' in jql
        assert "parent = RHAISTRAT-9999" in jql
        c.assert_called_once()  # nothing found: superseded, created fresh

    def test_failed_reconcile_fails_closed_no_blind_create(self, tmp_dir):
        """Reconcile cannot search: fail closed, never create blind."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "epic_id": "RHAISTRAT-9999-E001",
            "title": plan[0]["title"], "project": S.TARGET_PROJECT,
            "ts": "t"})
        with patch("jira_utils.search_issues_page",
                   side_effect=RuntimeError("net down")), \
             patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        create.assert_not_called()
        assert errors == 1


class TestJournalRecovery:
    """E2/E6: receipt-to-frontmatter recovery. A confirmed create whose
    frontmatter write was lost is restored from the journal; a receipt
    from an earlier plan (regenerated E00N ids) is not — the receipt
    carries the plan title, and a later unconfirmed intent defers to
    the reconcile step."""

    def _plan(self, epic_count=1):
        _setup_strategy(epic_count=epic_count)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        return _build_plan(epics, set())

    def test_receipt_recovered_before_create(self, tmp_dir):
        """Crash between receipt and frontmatter write: the rerun
        restores the key from the journal, never creating a duplicate."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t"})
        with patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        create.assert_not_called()
        assert errors == 0
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-501"
        data, _ = read_frontmatter(
            "artifacts/epic-tasks/RHAISTRAT-9999-E001.md")
        assert data["jira_key"] == "RHAI-501"

    def test_stale_receipt_from_old_plan_not_adopted(self, tmp_dir):
        """After cleanup + re-decomposition regenerates the same E00N
        ids, the old plan's receipt is not ours to adopt: the create
        runs fresh."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": "Old plan title", "ts": "t"})
        with patch("submit.create_issue", return_value="RHAI-777") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        c.assert_called_once()
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-777"

    def test_titleless_legacy_receipt_still_recovers(self, tmp_dir):
        """Journals predating the title record keep the unconditional
        recovery: an old run is not bricked by the identity check."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "ts": "t"})
        with patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        create.assert_not_called()
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-501"

    def test_later_unconfirmed_intent_blocks_recovery(self, tmp_dir):
        """A receipt followed by a newer unconfirmed intent: recovery
        must not adopt the old receipt — reconcile decides."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t"})
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "t2"})
        with patch("jira_utils.search_issues_page", return_value=([], None)), \
             patch("submit.create_issue", return_value="RHAI-888") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        # The reconcile superseded the intent, then created fresh —
        # never silently reusing the older receipt's key.
        c.assert_called_once()
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-888"

    def test_unpersistable_recovered_key_fails_closed(self, tmp_dir):
        """AISDLC-991 WI-05 review fix (qodo): a recovered key that
        cannot be saved to frontmatter is not a resume — the run must
        not skip the epic, label the strategy, or write anything while
        the plan holds no durable key."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t"})
        with patch("submit.update_frontmatter",
                   side_effect=OSError("disk full")) as save, \
             patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        save.assert_called_once()
        create.assert_not_called()      # never create past a failed save
        assert errors == 1
        assert not id_map               # nothing treated as created
        data, _ = read_frontmatter(plan[0]["path"])
        assert not data.get("jira_key")  # no phantom in-memory resume

    def test_unpersistable_recovered_key_blocks_submission(
            self, tmp_dir, submission_boundaries):
        """The same failure at the preflight: no Jira writes at all, and
        the journal record stays for a retry."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t"})
        mutations, _ = submission_boundaries
        with patch("submit.update_frontmatter",
                   side_effect=OSError("disk full")), \
             patch("jira_utils.api_call_with_retry", return_value={
                 "accountId": "test-account", "active": True}):
            assert S._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (0, 1)
        self_assert = [m for m in mutations.values()]
        for mutation in self_assert:
            mutation.assert_not_called()

    def test_receipt_recovered_before_preflight_guard(self, tmp_dir,
                                                      submission_boundaries):
        """AISDLC-991 WI-05 (bot HIGH): a crash between create and
        frontmatter-save leaves the strategy with linked epics and the
        journal with receipts, but no jira_key in the plan. The preflight
        must recover from the journal FIRST — the re-run resumes instead
        of being refused as a fresh breakdown."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t"})
        mutations, _ = submission_boundaries
        with patch("submit.has_existing_epics", return_value=True) as guard, \
             patch("jira_utils.api_call_with_retry", return_value={
                 "accountId": "test-account", "active": True}):
            assert S._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (0, 0)
        guard.assert_not_called()   # resume, not a refused fresh breakdown
        mutations["create_issue"].assert_not_called()
        data, _ = read_frontmatter(plan[0]["path"])
        assert data["jira_key"] == "RHAI-501"

    def test_unconfirmed_intent_reconciled_before_preflight_guard(
            self, tmp_dir, submission_boundaries):
        """AISDLC-991 WI-05 (round-2 #3): a crash between intent and
        create where the epic WAS created — reconcile adopts it BEFORE
        the fresh-breakdown guard, so the resume is not refused."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "t"})
        mutations, _ = submission_boundaries
        with patch("submit.has_existing_epics", return_value=True) as guard, \
             patch("jira_utils.search_issues_page", return_value=(
                 [{"key": "RHAI-42",
                   "fields": {"summary": plan[0]["title"],
                              "parent": {"key": "RHAISTRAT-9999"},
                              "project": {"key": S.TARGET_PROJECT}}}], None)), \
             patch("jira_utils.api_call_with_retry", return_value={
                 "accountId": "test-account", "active": True}):
            assert S._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (0, 0)
        guard.assert_not_called()
        mutations["create_issue"].assert_not_called()
        data, _ = read_frontmatter(plan[0]["path"])
        assert data["jira_key"] == "RHAI-42"

    def test_receipt_recovery_scoped_to_artifacts_dir(self, tmp_dir):
        """Two artifact trees must not adopt each other's receipts
        (E2): the journal lives under the artifacts dir in play."""
        plan = self._plan()
        import submit as S
        # Receipt recorded under a DIFFERENT artifacts root.
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": plan[0]["title"],
            "ts": "t"}, artifacts_dir="artifacts-other")
        with patch("submit.create_issue", return_value="RHAI-999") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999",
                                           artifacts_dir="artifacts")
        c.assert_called_once()  # the other tree's receipt is invisible
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-999"

    def test_receipt_records_plan_title(self, tmp_dir):
        """E2: the receipt carries the plan's title — the identity the
        recovery matches on."""
        plan = self._plan()
        import submit as S
        with patch("submit.create_issue", return_value="RHAI-501"), \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999")
        recs = S._journal_read("RHAISTRAT-9999")
        receipt = [r for r in recs if r["stage"] == "receipt"][0]
        assert receipt["title"] == plan[0]["title"]


class TestJournalRevocation:
    """AISDLC-991 WI-06: cleanup_epics records a revoke per cleaned epic;
    recovery never re-adopts a revoked key and reconcile never re-finds
    it — re-decomposition creates fresh."""

    def _plan(self, epic_count=1):
        _setup_strategy(epic_count=epic_count)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        return _build_plan(epics, set())

    def test_revoked_receipt_not_adopted_creates_fresh(self, tmp_dir):
        """A receipt whose key was revoked by cleanup: recovery refuses
        it and the create runs fresh."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "receipt", "epic_id": "RHAISTRAT-9999-E001",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t"})
        S._journal_append("RHAISTRAT-9999", {
            "stage": "revoke", "strat_id": "RHAISTRAT-9999",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t2"})
        with patch("submit.create_issue", return_value="RHAI-777") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        c.assert_called_once()
        assert errors == 0
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-777"

    def test_reconcile_supersedes_when_only_match_is_revoked(self, tmp_dir):
        """The search's only exact-summary match is a revoked (closed)
        epic: reconcile supersedes the intent, never adopting it."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "t"})
        S._journal_append("RHAISTRAT-9999", {
            "stage": "revoke", "strat_id": "RHAISTRAT-9999",
            "jira_key": "RHAI-42", "title": plan[0]["title"], "ts": "t2"})
        with patch("jira_utils.search_issues_page", return_value=(
                [{"key": "RHAI-42",
                  "fields": {"summary": plan[0]["title"],
                             "parent": {"key": "RHAISTRAT-9999"},
                             "project": {"key": S.TARGET_PROJECT}}}], None)), \
             patch("submit.create_issue", return_value="RHAI-888") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        c.assert_called_once()
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-888"
        stages = [r["stage"] for r in S._journal_read("RHAISTRAT-9999")]
        assert "supersede" in stages

    def test_revoked_plan_key_kept_for_resubmit(self, tmp_dir):
        """Combined-pass rule check (qodo rule 5135529): a file already
        carrying jira_key never produces a second Epic on resubmit,
        even after cleanup revoked it — CLAUDE.md's documented flow is
        skip-and-relink from the same artifacts; re-decomposition is
        the operator's path to fresh creation."""
        _setup_strategy(epic_count=1)
        _run_fm("set", "artifacts/epic-tasks/RHAISTRAT-9999-E001.md",
                "jira_key=RHAI-501")
        plan = _build_plan(_scan_epics("artifacts", "RHAISTRAT-9999"), set())
        assert plan[0]["jira_key"] == "RHAI-501"
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "revoke", "strat_id": "RHAISTRAT-9999",
            "jira_key": "RHAI-501", "title": plan[0]["title"], "ts": "t"})
        with patch("submit.create_issue") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        c.assert_not_called()        # skipped as already created
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-501"
        data, _ = read_frontmatter(plan[0]["path"])
        assert data["jira_key"] == "RHAI-501"

    def test_reconcile_ignores_foreign_title_intent(self, tmp_dir):
        """qodo review (WI-06): a pending intent from another plan (same
        epic id, different title) is never reconciled onto this plan —
        no adoption, no supersede; the create proceeds fresh."""
        plan = self._plan()
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": "Old plan title",
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "t"})
        with patch("jira_utils.search_issues_page") as search, \
             patch("submit.create_issue", return_value="RHAI-777") as c, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan,
                                           "RHAISTRAT-9999")
        search.assert_not_called()   # a foreign intent is not ours to settle
        c.assert_called_once()
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-777"
        stages = [r["stage"] for r in S._journal_read("RHAISTRAT-9999")]
        assert "supersede" not in stages


class TestLiveSourceRecheckEdgeCases:
    """E6/E8 pins the recheck's refusal surface beyond description
    mode."""

    WL = {"id": "rhai-initiative",
          "source": {"ready_labels": ["strat-creator-human-sign-off"],
                     "content": "attachment",
                     "processed_label": "epic-creator-auto-decomposed",
                     "attachment_template": "{key}-strategy.md"}}

    def _issue(self, content=b"# Strategy\n\nBody.\n", components=None):
        fields = {"summary": "S", "description": "ignored",
                  "priority": {"name": "Major"}, "status": {"name": "Open"},
                  "labels": ["strat-creator-human-sign-off"],
                  "issuelinks": [], "attachment": [
                      {"filename": "RHAISTRAT-9999-strategy.md",
                       "content": "https://x/att", "size": len(content),
                       "id": 1, "created": "2026-01-01"}]}
        if components is not None:
            fields["components"] = [{"name": c} for c in components]
        return {"key": "RHAISTRAT-9999", "fields": fields}

    def _fetch(self, content, repo_mode=False, components=None):
        from fetch_strategy import _write_strategy
        with patch("fetch_strategy.download_attachment",
                   return_value=content), \
             patch("fetch_strategy._repository_mode",
                   return_value=repo_mode):
            _write_strategy(self._issue(content, components),
                            workload=self.WL,
                            server="s", user="u", token="t")

    def test_missing_fingerprint_refuses(self, tmp_dir, capsys):
        """A bound-workload plan without a recorded fingerprint cannot
        be freshness-checked — refuse rather than compare nothing."""
        os.makedirs("artifacts/strat-tasks", exist_ok=True)
        fm = {"strat_id": "RHAISTRAT-9999", "title": "T",
              "workload_id": "rhai-initiative"}
        with open("artifacts/strat-tasks/RHAISTRAT-9999.md", "w") as f:
            f.write("---\n" + yaml.dump(fm) + "---\nbody\n")
        from submit import _recheck_live_source
        with patch("submit.get_issue", return_value=self._issue()), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"# Strategy\n\nBody.\n"), \
             patch("repository_resolution.repository_mode",
                   return_value=False):
            problem = _recheck_live_source("s", "u", "t", "RHAISTRAT-9999",
                                           self.WL)
        assert "no source_fingerprint" in problem
        assert "re-fetch and re-plan" in problem

    def test_attachment_identical_reupload_stays_fresh(self, tmp_dir):
        """E6: attachment-mode round-trip — fetch digests the attachment
        body; submit recomputes from the live issue with the same
        resolver. Identical bytes are fresh."""
        self._fetch(b"# Strategy\n\nBody.\n")
        from submit import _recheck_live_source
        with patch("submit.get_issue", return_value=self._issue()), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"# Strategy\n\nBody.\n"), \
             patch("repository_resolution.repository_mode",
                   return_value=False):
            assert _recheck_live_source("s", "u", "t", "RHAISTRAT-9999",
                                        self.WL) is None

    def test_attachment_changed_bytes_go_stale(self, tmp_dir):
        """E6: changed attachment bytes between fetch and submit refuse
        the submission as a content change."""
        self._fetch(b"# Strategy\n\nBody.\n")
        from submit import _recheck_live_source
        with patch("submit.get_issue", return_value=self._issue()), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"# Strategy\n\nEDITED\n"), \
             patch("repository_resolution.repository_mode",
                   return_value=False):
            problem = _recheck_live_source("s", "u", "t", "RHAISTRAT-9999",
                                           self.WL)
        assert "changed since fetch" in problem

    def test_repository_mode_mismatch_names_the_flag(self, tmp_dir):
        """E8: the components payload exists only in repository mode, so
        a fetch/submit flag mismatch reads as a fingerprint change. The
        refusal must say what actually happened, not 'content changed'."""
        self._fetch(b"# Strategy\n\nBody.\n", repo_mode=True,
                    components=["Model Runtimes"])
        from submit import _recheck_live_source
        with patch("submit.get_issue",
                   return_value=self._issue(
                       components=["Model Runtimes"])), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"# Strategy\n\nBody.\n"), \
             patch("repository_resolution.repository_mode",
                   return_value=False):
            problem = _recheck_live_source("s", "u", "t", "RHAISTRAT-9999",
                                           self.WL)
        assert "repository mode differs" in problem
        assert "EPIC_CREATOR_REPOSITORY_MODE" in problem

    def test_matching_repository_mode_stays_fresh(self, tmp_dir):
        """The flag message fires only on a mismatch: same flag on both
        sides with identical content stays fresh."""
        self._fetch(b"# Strategy\n\nBody.\n", repo_mode=True,
                    components=["Model Runtimes"])
        from submit import _recheck_live_source
        with patch("submit.get_issue",
                   return_value=self._issue(
                       components=["Model Runtimes"])), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"# Strategy\n\nBody.\n"), \
             patch("repository_resolution.repository_mode",
                   return_value=True):
            assert _recheck_live_source("s", "u", "t", "RHAISTRAT-9999",
                                        self.WL) is None


class TestJournalArtifactsDirThreading:
    """fs-review f_c49f0b: E2's artifacts_dir isolation reached the recovery
    block but not the reconcile helpers — under a custom --artifacts-dir the
    crash-recovery guarantees silently read the wrong journal."""

    def _plan(self):
        _setup_strategy(epic_count=1)
        epics = _scan_epics("artifacts", "RHAISTRAT-9999")
        return _build_plan(epics, set())

    def test_reconcile_reads_custom_artifacts_dir(self, tmp_dir):
        """An unconfirmed intent recorded under the custom dir must reach
        the reconcile path — adopt the found issue, never create blind."""
        import submit as S
        plan = self._plan()
        os.makedirs("artifacts-custom/submission-journal", exist_ok=True)
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "t"}, artifacts_dir="artifacts-custom")
        with patch("jira_utils.search_issues_page", return_value=(
                [{"key": "RHAI-42",
                  "fields": {"summary": plan[0]["title"],
                             "parent": {"key": "RHAISTRAT-9999"},
                             "project": {"key": S.TARGET_PROJECT}}}], None)), \
             patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            id_map, errors = _create_epics("s", "u", "t", plan, "RHAISTRAT-9999",
                                           artifacts_dir="artifacts-custom")
        create.assert_not_called()
        assert errors == 0
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-42"

    def test_intent_and_receipt_written_to_custom_artifacts_dir(self, tmp_dir):
        """Every journal write in the create path lands under the artifacts
        dir in play — the default tree stays untouched."""
        import submit as S
        plan = self._plan()
        with patch("submit.create_issue", return_value="RHAI-501"), \
             patch("submit.markdown_to_adf", return_value={}):
            _create_epics("s", "u", "t", plan, "RHAISTRAT-9999",
                          artifacts_dir="artifacts-custom")
        recs = S._journal_read("RHAISTRAT-9999", "artifacts-custom")
        assert [r["stage"] for r in recs] == ["intent", "receipt"]
        assert not os.path.exists("artifacts/submission-journal/RHAISTRAT-9999.jsonl")


class TestRoundThreePins:
    """jctanner round-3 merge edits: the test pins round 2 asked for."""

    def test_ambiguous_intent_adopts_match_on_second_page(self, tmp_dir):
        """F1/E1: the reconcile must actually paginate — a match landing
        past the first page is still adopted, and the page-2 token is
        threaded through the helper call."""
        _setup_strategy(epic_count=1)
        plan = _build_plan(_scan_epics("artifacts", "RHAISTRAT-9999"), set())
        import submit as S
        S._journal_append("RHAISTRAT-9999", {
            "stage": "intent", "strat_id": "RHAISTRAT-9999",
            "epic_id": "RHAISTRAT-9999-E001", "title": plan[0]["title"],
            "project": S.TARGET_PROJECT, "issue_type": S.TARGET_ISSUE_TYPE,
            "parent": "RHAISTRAT-9999", "ts": "2026-12-11T00:00:00Z"})
        with patch("submit.create_issue") as create, \
             patch("submit.markdown_to_adf", return_value={}):
            with patch("jira_utils.search_issues_page",
                       side_effect=[
                           ([], "page-2"),
                           ([{"key": "RHAI-42",
                              "fields": {"summary": plan[0]["title"],
                                         "parent": {"key": "RHAISTRAT-9999"},
                                         "project": {"key": S.TARGET_PROJECT}}}],
                            None)]) as search:
                id_map, errors = _create_epics("s", "u", "t", plan,
                                               "RHAISTRAT-9999")
        create.assert_not_called()
        assert errors == 0
        assert id_map["RHAISTRAT-9999-E001"] == "RHAI-42"
        assert search.call_count == 2
        assert search.call_args_list[1].kwargs.get("next_page_token") == "page-2"

    def test_link_failure_blocks_label_with_all_keys_present(
            self, tmp_dir, submission_boundaries):
        """F1/E3: all epic keys exist but a dependency link failed — the
        processed label must NOT be applied (under processed-label skip
        policy, a premature label is a permanent silent skip of a
        partial publish)."""
        _setup_strategy(epic_count=1)
        plan = _build_plan(_scan_epics("artifacts", "RHAISTRAT-9999"), set())
        submission_boundaries[0]["_create_dependency_links"].return_value = 1
        with patch("jira_utils.api_call_with_retry", side_effect=[
            {"accountId": "test-account", "active": True},
            {"issues": [{"key": "RHAISTRAT-9999"}], "isLast": True},
        ]):
            assert submit_module._submit_strategy(
                "s", "u", "t", "RHAISTRAT-9999", plan, False) == (1, 1)
        submission_boundaries[0]["create_issue"].assert_called_once()
        submission_boundaries[0]["_label_strategy"].assert_not_called()

    def test_stateless_tagged_source_refused(self, tmp_dir, capsys):
        """F1/E4: a workload-tagged source with no pipeline state is
        refused — never submitted through the ungated legacy flow, and
        no Jira write is attempted."""
        _setup_strategy(epic_count=1)
        os.makedirs("artifacts/strat-tasks", exist_ok=True)
        with open("artifacts/strat-tasks/RHAISTRAT-9999.md", "w") as f:
            f.write("---\n" + yaml.dump(
                {"strat_id": "RHAISTRAT-9999", "title": "T",
                 "workload_id": "rhai-initiative"}) + "---\nbody\n")
        with patch("submit._current_workload", return_value=None), \
             patch("submit.require_env", return_value=("s", "u", "t")), \
             patch("submit.create_issue") as create, \
             patch("submit.get_issue") as read, \
             patch("sys.argv", ["submit.py", "RHAISTRAT-9999"]):
            from submit import main
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 1
        create.assert_not_called()
        read.assert_not_called()
        assert "workload-tagged" in capsys.readouterr().err

    @pytest.mark.parametrize("body", [
        "---\n{ broken yaml\n---\nbody\n",   # parse failure
        "no frontmatter at all\n",              # {} without raising
    ])
    def test_stateless_unreadable_source_refused(self, tmp_dir, capsys,
                                                 body):
        """AISDLC-991 WI-13 (bot LOW submit.py:1466): a source artifact
        that exists but cannot yield its workload tag — a parse failure
        OR a present file with no usable frontmatter — must not fall
        through to the ungated legacy path; a stateless submission is
        refused."""
        _setup_strategy(epic_count=1)
        os.makedirs("artifacts/strat-tasks", exist_ok=True)
        with open("artifacts/strat-tasks/RHAISTRAT-9999.md", "w") as f:
            f.write(body)
        with patch("submit._current_workload", return_value=None), \
             patch("submit.require_env", return_value=("s", "u", "t")), \
             patch("submit.create_issue") as create, \
             patch("submit.get_issue") as read, \
             patch("sys.argv", ["submit.py", "RHAISTRAT-9999"]):
            from submit import main
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 1
        create.assert_not_called()
        read.assert_not_called()
        assert "unreadable" in capsys.readouterr().err


class TestRecheckContentFailureSkips:
    """F2: a per-ticket content failure in the live recheck raises a
    domain error the batch loop catches — one strategy skips."""

    WL = {"id": "rhai-initiative",
          "source": {"ready_labels": ["strat-creator-human-sign-off"],
                     "content": "attachment",
                     "processed_label": "epic-creator-auto-decomposed",
                     "attachment_template": "{key}-strategy.md"}}

    def _issue(self, content=b"# Strategy\n\nBody.\n"):
        return {"key": "RHAISTRAT-9999", "fields": {
            "summary": "S", "description": "ignored",
            "priority": {"name": "Major"}, "status": {"name": "Open"},
            "labels": ["strat-creator-human-sign-off"],
            "issuelinks": [], "attachment": [{
                "filename": "RHAISTRAT-9999-strategy.md",
                "content": "https://x/att", "size": len(content),
                "id": 1, "created": "2026-01-01"}]}}

    def test_whitespace_attachment_raises_domain_error(self, tmp_dir):
        from fetch_strategy import content_fingerprint
        os.makedirs("artifacts/strat-tasks", exist_ok=True)
        live = self._issue()
        fm = {"strat_id": "RHAISTRAT-9999", "title": "T",
              "workload_id": "rhai-initiative",
              "source_fingerprint": content_fingerprint(
                  live["fields"], "# Strategy\n\nBody.\n", None, self.WL)}
        with open("artifacts/strat-tasks/RHAISTRAT-9999.md", "w") as f:
            f.write("---\n" + yaml.dump(fm) + "---\nbody\n")
        from fetch_strategy import SourceContentError
        from submit import _recheck_live_source
        with patch("submit.get_issue", return_value=self._issue()), \
             patch("fetch_strategy.download_attachment",
                   return_value=b"   \n"), \
             patch("repository_resolution.repository_mode",
                   return_value=False):
            with pytest.raises(SourceContentError, match="is empty"):
                _recheck_live_source("s", "u", "t", "RHAISTRAT-9999",
                                     self.WL)


    def test_recheck_content_failure_skips_each_strategy(self, tmp_dir, capsys):
        """F2 main()-level: a per-ticket content failure in the live
        recheck is caught per strategy — every strategy reports its own
        error and the batch never tracebacks. Deleting the except
        clause in main() fails this test."""
        import urllib.error
        _setup_strategy(strat_id="RHAISTRAT-9998")
        _setup_strategy(strat_id="RHAISTRAT-9999")
        os.makedirs("artifacts/strat-tasks", exist_ok=True)
        from fetch_strategy import content_fingerprint
        for sid in ("RHAISTRAT-9998", "RHAISTRAT-9999"):
            fields = {"summary": "S", "description": "d",
                      "priority": {"name": "Major"}, "status": {"name": "Open"},
                      "labels": ["strat-creator-human-sign-off"],
                      "issuelinks": [], "attachment": [{
                          "filename": f"{sid}-strategy.md",
                          "content": "https://x/att", "size": 10,
                          "id": 1, "created": "2026-01-01"}]}
            fp = content_fingerprint(fields, "# Strategy\n\nBody.\n",
                                     None, self.WL)
            with open(f"artifacts/strat-tasks/{sid}.md", "w") as f:
                f.write("---\n" + yaml.dump(
                    {"strat_id": sid, "title": "T",
                     "workload_id": self.WL["id"],
                     "source_fingerprint": fp}) + "---\nbody\n")

        def live_issue(server, user, token, key, fields=None):
            return {"key": key, "fields": {
                "summary": "S", "description": "d",
                "priority": {"name": "Major"}, "status": {"name": "Open"},
                "labels": ["strat-creator-human-sign-off"],
                "issuelinks": [], "attachment": [{
                    "filename": f"{key}-strategy.md",
                    "content": "https://x/att", "size": 10,
                    "id": 1, "created": "2026-01-01"}]}}

        wl = dict(self.WL, _scoring={"pass_score": 10})
        with patch("submit._current_workload", return_value=wl), \
             patch("submit.require_env", return_value=("s", "u", "t")), \
             patch("submit.get_issue", side_effect=live_issue), \
             patch("submit.create_issue") as create, \
             patch("fetch_strategy.download_attachment",
                   side_effect=urllib.error.URLError("gone")), \
             patch("repository_resolution.repository_mode",
                   return_value=False), \
             patch("sys.argv", ["submit.py", "RHAISTRAT-9998",
                                "RHAISTRAT-9999"]):
            from submit import main
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 1
        create.assert_not_called()
        assert capsys.readouterr().err.count("Live source recheck") == 2
