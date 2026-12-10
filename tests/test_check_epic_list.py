#!/usr/bin/env python3
"""Tests for scripts/check_epic_list.py — epic files vs the summary's Epic List."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from check_epic_list import (
    check_strategy,
    epic_list_section,
    find_epic_artifacts,
    listed_epic_ids,
    main,
)

PYTHON = sys.executable
SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts",
                      "check_epic_list.py")
STRAT = "RHAISTRAT-9999"
EPIC_DIR = "artifacts/epic-tasks"


@pytest.fixture
def tmp_dir(tmp_path):
    orig = os.getcwd()
    os.chdir(tmp_path)
    os.makedirs(EPIC_DIR)
    yield tmp_path
    os.chdir(orig)


def _touch(name):
    path = os.path.join(EPIC_DIR, name)
    with open(path, "w") as f:
        f.write("---\nepic_id: x\n---\n## Title\n\nEpic\n")
    return path


def _epic(epic, strat=STRAT, sidecar=True):
    _touch(f"{strat}-{epic}.md")
    if sidecar:
        _touch(f"{strat}-{epic}-ai-signals.md")


def _table(*ids, header="| ID | Title | Type | Team | Priority |"):
    rows = "".join(f"| {i} | Title | Implementation | Team | P1 |\n"
                   for i in ids)
    return f"{header}\n|---|---|---|---|---|\n{rows}"


def _summary(body, strat=STRAT, frontmatter=True):
    path = os.path.join(EPIC_DIR, f"{strat}-decomposition.md")
    with open(path, "w") as f:
        if frontmatter:
            f.write(f"---\nparent_strat: {strat}\nepic_count: 3\n---\n")
        f.write(body)
    return path


def _plan(*ids):
    return (f"## Epic List\n\n{_table(*ids)}\n"
            "## Dependency DAG\n\n```mermaid\ngraph TD\n"
            "  E001 --> E002\n  E001 --> E003\n```\n")


def _run(*args):
    return subprocess.run([PYTHON, SCRIPT, *args],
                          capture_output=True, text=True)


class TestCrossCheck:
    def test_merged_epic_left_on_disk_is_reported(self, tmp_dir):
        # The revise-time case from #118: E003 merged into E002 but its
        # files were not deleted.
        _summary(_plan("E001", "E002"))
        for epic in ("E001", "E002", "E003"):
            _epic(epic)
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-E003" in result.stdout
        assert f"{STRAT}-E003.md" in result.stdout
        assert f"{STRAT}-E003-ai-signals.md" in result.stdout
        assert f"{STRAT}-E001:" not in result.stdout
        assert f"{STRAT}-E002:" not in result.stdout
        assert "1 unlisted, 0 missing" in result.stdout

    def test_all_files_listed_passes(self, tmp_dir):
        _summary(_plan("E001", "E002", "E003"))
        for epic in ("E001", "E002", "E003"):
            _epic(epic)
        result = _run(STRAT)
        assert result.returncode == 0, result.stdout
        assert "3 listed, 3 epic files, 0 unlisted, 0 missing" in result.stdout

    def test_listed_epic_without_file_is_reported(self, tmp_dir):
        _summary(_plan("E001", "E002", "E003"))
        _epic("E001")
        _epic("E002")
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"MISSING {STRAT}-E003" in result.stdout
        assert "UNLISTED" not in result.stdout

    def test_leftover_sidecar_is_reported(self, tmp_dir):
        # The epic file was deleted but its ai-signals file was not.
        _summary(_plan("E001"))
        _epic("E001")
        _touch(f"{STRAT}-E002-ai-signals.md")
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-E002: leftover ai-signals file" \
            in result.stdout

    def test_full_key_ids_are_accepted(self, tmp_dir):
        _summary(_plan(f"{STRAT}-E001", f"`{STRAT}-E002`"))
        _epic("E001")
        _epic("E002")
        assert _run(STRAT).returncode == 0

    def test_branch_files_matched(self, tmp_dir):
        _summary(_plan("E001", "BRANCH-A-E002", f"{STRAT}-BRANCH-B-E002"))
        _epic("E001")
        _epic("BRANCH-A-E002")
        _epic("BRANCH-B-E002")
        _epic("BRANCH-B-E003")
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-BRANCH-B-E003" in result.stdout
        assert f"{STRAT}-BRANCH-A-E002:" not in result.stdout
        assert f"{STRAT}-BRANCH-B-E002:" not in result.stdout
        assert "MISSING" not in result.stdout

    def test_branch_row_does_not_list_main_plan_epic(self, tmp_dir):
        _summary(_plan("E001", "BRANCH-A-E002"))
        _epic("E001")
        _epic("E002")
        _epic("BRANCH-A-E002")
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-E002:" in result.stdout

    def test_extended_strategy_key_ignored(self, tmp_dir):
        # RHAISTRAT-99990 extends RHAISTRAT-9999: neither its files nor its
        # IDs in the table belong to this strategy.
        _summary(_plan("E001", "RHAISTRAT-99990-E002"))
        _epic("E001")
        _epic("E001", strat="RHAISTRAT-99990")
        _epic("E002", strat="RHAISTRAT-99990")
        result = _run(STRAT)
        assert result.returncode == 0, result.stdout
        assert "1 listed, 1 epic files" in result.stdout

    def test_other_strategy_id_in_table_is_not_listed(self, tmp_dir):
        _summary(_plan("E001", "RHAISTRAT-1-E002"))
        _epic("E001")
        _epic("E002")
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-E002" in result.stdout

    def test_dependency_column_does_not_list_an_epic(self, tmp_dir):
        # E003 is gone from the ID column but still named as a dependency.
        body = ("## Epic List\n\n| ID | Title | Dependencies |\n|---|---|---|\n"
                "| E001 | A | — |\n| E002 | B | E001, E003 |\n")
        _summary(body)
        for epic in ("E001", "E002", "E003"):
            _epic(epic)
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-E003" in result.stdout

    def test_id_column_found_by_header(self, tmp_dir):
        body = _table("E001", "E002", header="| # | Epic ID | Title | Team | P |")
        body = body.replace("| E001 |", "| 1 | E001 |").replace(
            "| E002 |", "| 2 | E002 |")
        _summary(f"## Epic List\n\n{body}")
        _epic("E001")
        _epic("E002")
        assert _run(STRAT).returncode == 0

    def test_ids_outside_epic_list_do_not_count(self, tmp_dir):
        body = (_plan("E001", "E002")
                + "\n## HLR Traceability Matrix\n\n| HLR | Epic |\n|---|---|\n"
                "| HLR-1 | E003 |\n")
        _summary(body)
        for epic in ("E001", "E002", "E003"):
            _epic(epic)
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-E003" in result.stdout


    def test_fenced_table_in_epic_list_does_not_count(self, tmp_dir):
        # A fenced example table inside the Epic List is not part of the plan.
        body = ("## Epic List\n\n" + _table("E001")
                + "\nExample of a row:\n\n```markdown\n" + _table("E002")
                + "```\n\n## Dependency DAG\n\nE001\n")
        _summary(body)
        _epic("E001")
        _epic("E002")
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"UNLISTED {STRAT}-E002" in result.stdout
        assert "1 listed" in result.stdout

    def test_fenced_table_does_not_make_epic_missing(self, tmp_dir):
        body = ("## Epic List\n\n" + _table("E001")
                + "\n~~~\n" + _table("E002") + "~~~\n")
        _summary(body)
        _epic("E001")
        result = _run(STRAT)
        assert result.returncode == 0, result.stdout
        assert "MISSING" not in result.stdout


class TestMissingPlan:
    def test_missing_summary_is_an_error(self, tmp_dir):
        _epic("E001")
        result = _run(STRAT)
        assert result.returncode == 1
        assert "ERROR" in result.stdout
        assert "not found" in result.stdout

    def test_missing_epic_list_is_an_error(self, tmp_dir):
        _summary("## Dependency DAG\n\nE001\n")
        _epic("E001")
        result = _run(STRAT)
        assert result.returncode == 1
        assert "no Epic List section" in result.stdout

    def test_epic_list_without_ids_is_an_error(self, tmp_dir):
        _summary("## Epic List\n\nTBD\n\n## Dependency DAG\n\n| E001 |\n")
        _epic("E001")
        result = _run(STRAT)
        assert result.returncode == 1
        assert "names no epic IDs" in result.stdout

    def test_malformed_frontmatter_is_an_error(self, tmp_dir):
        _summary("---\nepic_count: [unclosed\n---\n" + _plan("E001"),
                 frontmatter=False)
        _epic("E001")
        result = _run(STRAT)
        assert result.returncode == 1
        assert "cannot read" in result.stdout

    def test_usage_error(self, tmp_dir):
        assert _run().returncode == 2


class TestParsing:
    def test_section_ends_at_next_heading(self):
        body = "## Epic List\n\n| ID |\n|---|\n| E001 |\n## Other\n| E002 |\n"
        assert listed_epic_ids(epic_list_section(body), STRAT) == \
            [f"{STRAT}-E001"]

    def test_subheading_stays_in_section(self):
        body = ("## Epic List\n\n### Main plan\n\n| ID |\n|---|\n| E001 |\n"
                "### Branch A\n\n| ID |\n|---|\n| BRANCH-A-E002 |\n"
                "## Dependency DAG\n")
        assert listed_epic_ids(epic_list_section(body), STRAT) == \
            [f"{STRAT}-E001", f"{STRAT}-BRANCH-A-E002"]

    def test_heading_inside_code_fence_ignored(self):
        body = ("## Epic List\n\n```\n# not a heading\n```\n"
                "| ID |\n|---|\n| E001 |\n")
        assert listed_epic_ids(epic_list_section(body), STRAT) == \
            [f"{STRAT}-E001"]

    def test_no_epic_list_heading(self):
        assert epic_list_section("## Epics\n\n| E001 |\n") is None

    def test_markdown_decoration_stripped(self):
        lines = ["| ID | Title |", "|:--|--|", "| **E001** | A |",
                 "| [E002](x.md) | B |"]
        assert listed_epic_ids(lines, STRAT) == \
            [f"{STRAT}-E001", f"{STRAT}-E002"]

    def test_link_destination_is_not_an_epic_id(self):
        lines = ["| ID | Title |", "|--|--|",
                 f"| [E002]({STRAT}-E003.md) | B |"]
        assert listed_epic_ids(lines, STRAT) == [f"{STRAT}-E002"]

    def test_table_without_header_row(self):
        lines = ["| E001 | A |", "| E002 | B |"]
        assert listed_epic_ids(lines, STRAT) == \
            [f"{STRAT}-E001", f"{STRAT}-E002"]

    def test_find_epic_artifacts_ignores_summary_and_other_keys(self, tmp_dir):
        _summary(_plan("E001"))
        _epic("E001")
        _epic("E001", strat="RHAISTRAT-99990")
        found = find_epic_artifacts("artifacts", STRAT)
        assert list(found) == [f"{STRAT}-E001"]
        assert found[f"{STRAT}-E001"]["sidecars"] == [
            os.path.join(EPIC_DIR, f"{STRAT}-E001-ai-signals.md")]

    def test_check_strategy_returns_mismatches(self, tmp_dir):
        _summary(_plan("E001", "E002"))
        _epic("E001")
        _epic("E003")
        errors, unlisted, missing, listed, _ = check_strategy(
            "artifacts", STRAT)
        assert errors == []
        assert unlisted == [f"{STRAT}-E003"]
        assert missing == [f"{STRAT}-E002"]
        assert listed == [f"{STRAT}-E001", f"{STRAT}-E002"]

    def test_multiple_strategies_fail_if_any_fails(self, tmp_dir, capsys):
        _summary(_plan("E001"))
        _epic("E001")
        _summary(_plan("E001"), strat="RHAISTRAT-9998")
        _epic("E001", strat="RHAISTRAT-9998")
        _epic("E002", strat="RHAISTRAT-9998")
        assert main([STRAT]) == 0
        assert main([STRAT, "RHAISTRAT-9998"]) == 1
        assert "UNLISTED RHAISTRAT-9998-E002" in capsys.readouterr().out

    def test_custom_artifacts_dir(self, tmp_dir):
        os.makedirs("other/epic-tasks")
        with open(f"other/epic-tasks/{STRAT}-decomposition.md", "w") as f:
            f.write(_plan("E001"))
        with open(f"other/epic-tasks/{STRAT}-E001.md", "w") as f:
            f.write("epic\n")
        assert _run("--artifacts-dir", "other", STRAT).returncode == 0
        assert _run(STRAT).returncode == 1
