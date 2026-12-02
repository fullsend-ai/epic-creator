#!/usr/bin/env python3
"""Tests for scripts/check_ai_scores.py — null AI implementability scores."""
import os
import subprocess
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from check_ai_scores import (
    STATUS_NO_SIGNALS,
    STATUS_NULL,
    STATUS_SCORED,
    STATUS_UNREADABLE,
    check_epic,
    check_strategy,
    format_result,
)

PYTHON = sys.executable
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "scripts")
SCRIPT = os.path.join(SCRIPTS, "check_ai_scores.py")
COMPUTE = os.path.join(SCRIPTS, "compute_ai_scores.py")
STRAT = "RHAISTRAT-9999"

AI = {"change_specificity": 1, "pattern_precedent": 1}
INV = {"question_specificity": 1, "source_accessibility": 1,
       "local_runnability": 1, "cluster_hardware_dependence": 0,
       "human_judgment_required": 0}


@pytest.fixture
def tmp_dir(tmp_path):
    orig = os.getcwd()
    os.chdir(tmp_path)
    yield tmp_path
    os.chdir(orig)


def _write_epic(name, **fields):
    data = {"epic_id": name, "title": "Epic", "parent_strat": STRAT,
            "component": "Dashboard", "team": "Team",
            "type": "Implementation", "priority": "P1", **fields}
    path = f"artifacts/epic-tasks/{name}.md"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("---\n" + yaml.dump(data, sort_keys=False) + "---\nBody\n")
    return path


def _run(*args, script=SCRIPT):
    return subprocess.run([PYTHON, script, *args],
                          capture_output=True, text=True)


def _statuses(results):
    return {r["epic_id"]: r["status"] for r in results}


class TestCheckEpic:
    def test_scored(self):
        assert check_epic({"ai_signals": AI, "ai_implementability_score": 2,
                           "ai_implementability": "Medium"})[0] == STATUS_SCORED

    def test_zero_score_counts_as_scored(self):
        assert check_epic({"ai_signals": {}, "ai_implementability_score": 0,
                           "ai_implementability": "Medium"})[0] == STATUS_SCORED

    def test_no_signal_block_is_ignored(self):
        assert check_epic({"type": "Implementation"})[0] == STATUS_NO_SIGNALS

    def test_null_score_and_class(self):
        status, null_fields, problem = check_epic(
            {"type": "Implementation", "ai_signals": AI})
        assert status == STATUS_NULL
        assert null_fields == ["ai_implementability_score",
                               "ai_implementability"]
        assert problem is None

    def test_null_class_only(self):
        status, null_fields, _ = check_epic(
            {"type": "Investigation", "investigation_signals": INV,
             "ai_implementability_score": 3})
        assert status == STATUS_NULL
        assert null_fields == ["ai_implementability"]

    def test_mismatched_block_explains_cause(self):
        status, _, problem = check_epic(
            {"type": "Investigation", "ai_signals": AI})
        assert status == STATUS_NULL
        assert "investigation_signals" in problem and "missing" in problem

    def test_non_mapping_block_explains_cause(self):
        _, _, problem = check_epic(
            {"type": "Implementation", "ai_signals": "high"})
        assert "not a mapping" in problem


class TestCheckStrategy:
    def test_flags_every_unscored_epic_including_branches(self, tmp_dir):
        _write_epic(f"{STRAT}-E001", ai_signals=AI)
        _write_epic(f"{STRAT}-E002", type="Investigation",
                    investigation_signals=INV)
        _write_epic(f"{STRAT}-BRANCH-A-E003", ai_signals=AI,
                    branch="A", gated_by=f"{STRAT}-E002")
        _write_epic(f"{STRAT}-E004")  # no signals: ignored
        assert _statuses(check_strategy("artifacts", STRAT)) == {
            f"{STRAT}-E001": STATUS_NULL,
            f"{STRAT}-E002": STATUS_NULL,
            f"{STRAT}-BRANCH-A-E003": STATUS_NULL,
            f"{STRAT}-E004": STATUS_NO_SIGNALS,
        }

    def test_rationale_files_are_not_checked(self, tmp_dir):
        _write_epic(f"{STRAT}-E001", ai_signals=AI,
                    ai_implementability_score=2, ai_implementability="Medium")
        with open(f"artifacts/epic-tasks/{STRAT}-E001-ai-signals.md",
                  "w") as f:
            f.write("---\nai_signals:\n  change_specificity: 1\n---\n")
        assert _statuses(check_strategy("artifacts", STRAT)) == {
            f"{STRAT}-E001": STATUS_SCORED}

    def test_unparseable_frontmatter_is_flagged(self, tmp_dir):
        os.makedirs("artifacts/epic-tasks")
        with open(f"artifacts/epic-tasks/{STRAT}-E001.md", "w") as f:
            f.write("---\n| Signal | Value |\n---\nBody\n")
        [result] = check_strategy("artifacts", STRAT)
        assert result["status"] == STATUS_UNREADABLE
        assert "UNREADABLE" in format_result(result, STRAT)

    @pytest.mark.parametrize("content", [
        "---\nepic_id: x\nai_signals:\n  change_specificity: 1\nBody\n",
        "---\n- a\n- b\n---\nBody\n",
    ], ids=["missing-closing-delimiter", "non-mapping-root"])
    def test_malformed_frontmatter_is_unreadable(self, tmp_dir, content):
        os.makedirs("artifacts/epic-tasks")
        with open(f"artifacts/epic-tasks/{STRAT}-E001.md", "w") as f:
            f.write(content)
        [result] = check_strategy("artifacts", STRAT)
        assert result["status"] == STATUS_UNREADABLE
        assert "UNREADABLE" in format_result(result, STRAT)
        completed = _run(STRAT)
        assert completed.returncode == 1
        assert f"UNREADABLE {STRAT}-E001" in completed.stdout

    def test_message_names_fields_and_fix(self, tmp_dir):
        _write_epic(f"{STRAT}-E001", ai_signals=AI)
        [result] = check_strategy("artifacts", STRAT)
        message = format_result(result, STRAT)
        assert message.startswith(f"NULL {STRAT}-E001: has ai_signals but "
                                  "ai_implementability_score and "
                                  "ai_implementability are null")
        assert f"python3 scripts/compute_ai_scores.py {STRAT}" in message

    def test_artifacts_dir_option(self, tmp_dir):
        _write_epic(f"{STRAT}-E001", ai_signals=AI)
        os.rename("artifacts", "other")
        assert check_strategy("artifacts", STRAT) == []
        assert len(check_strategy("other", STRAT)) == 1


class TestCli:
    def test_null_scores_exit_1(self, tmp_dir):
        _write_epic(f"{STRAT}-E001", ai_signals=AI)
        _write_epic(f"{STRAT}-E002", type="Investigation",
                    investigation_signals=INV)
        result = _run(STRAT)
        assert result.returncode == 1
        assert f"NULL {STRAT}-E001" in result.stdout
        assert f"NULL {STRAT}-E002" in result.stdout
        assert "0 scored, 2 with signals but a null score" in result.stdout

    def test_exits_0_after_scoring(self, tmp_dir):
        _write_epic(f"{STRAT}-E001", ai_signals=AI)
        _write_epic(f"{STRAT}-E002", type="Investigation",
                    investigation_signals=INV)
        _write_epic(f"{STRAT}-BRANCH-A-E003", ai_signals=AI,
                    branch="A", gated_by=f"{STRAT}-E002")
        _write_epic(f"{STRAT}-E004")
        assert _run(STRAT, script=COMPUTE).returncode == 0
        result = _run(STRAT)
        assert result.returncode == 0, result.stdout
        assert "3 scored" in result.stdout
        assert "1 without signals" in result.stdout

    def test_no_epics_exit_0(self, tmp_dir):
        assert _run(STRAT).returncode == 0

    def test_usage_error_exit_2(self, tmp_dir):
        assert _run().returncode == 2
