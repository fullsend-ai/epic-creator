#!/usr/bin/env python3
"""Tests for scripts/compute_dag_metrics.py — epic_count and critical_path_length from the epic files."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pipeline_state
from artifact_utils import read_frontmatter, write_frontmatter
import compute_dag_metrics
from compute_dag_metrics import MetricsError, compute_for_strategy, compute_metrics, longest_chain

SID = "RHAISTRAT-9100"
DIR = "artifacts/epic-tasks"


@pytest.fixture
def tmp_dir(tmp_path):
    orig = os.getcwd()
    os.chdir(tmp_path)
    os.makedirs(DIR)
    yield tmp_path
    os.chdir(orig)


def _epic(short, deps=(), sid=SID):
    """Write an epic file with only the frontmatter this script reads."""
    eid = f"{sid}-{short}"
    lines = ["---", f"epic_id: {eid}"]
    if deps:
        lines.append("dependencies:")
        lines += [f"- {sid}-{d}" for d in deps]
    else:
        lines.append("dependencies: []")
    lines += ["---", "", f"# {eid}", ""]
    with open(os.path.join(DIR, eid + ".md"), "w") as f:
        f.write("\n".join(lines))


def _summary(epic_count=1, cpl=1, sid=SID, **extra):
    path = os.path.join(DIR, f"{sid}-decomposition.md")
    write_frontmatter(path, {"parent_strat": sid, "epic_count": epic_count,
                             "critical_path_length": cpl, **extra}, "decomp-summary")
    return path


class TestLongestChain:
    def test_counts_epics_not_edges(self):
        deps = {"a": [], "b": ["a"], "c": ["b"]}
        assert longest_chain({"a", "b", "c"}, deps) == 3

    def test_diamond(self):
        deps = {"a": [], "b": ["a"], "c": ["a"], "d": ["b", "c"]}
        assert longest_chain(set(deps), deps) == 3

    def test_edges_outside_nodes_ignored(self):
        deps = {"a": [], "b": ["a", "x"]}
        assert longest_chain({"a", "b"}, deps) == 2

    def test_cycle_is_none(self):
        deps = {"a": ["b"], "b": ["a"]}
        assert longest_chain({"a", "b"}, deps) is None

    def test_empty(self):
        assert longest_chain(set(), {}) == 0


class TestComputeMetrics:
    def test_chain_plus_independent_epic(self, tmp_dir):
        _epic("E001"); _epic("E002", ["E001"]); _epic("E003", ["E002"]); _epic("E004")
        assert compute_metrics(SID) == {"epic_count": 4, "critical_path_length": 3}

    def test_branches_counted_but_off_the_critical_path(self, tmp_dir):
        _epic("E001"); _epic("E002", ["E001"])
        _epic("BRANCH-A-E003", ["E001"]); _epic("BRANCH-A-E004", ["BRANCH-A-E003"])
        assert compute_metrics(SID) == {"epic_count": 4, "critical_path_length": 2}

    def test_companion_and_summary_files_not_counted(self, tmp_dir):
        _epic("E001"); _epic("E002", ["E001"])
        for name in (f"{SID}-E001-ai-signals.md", f"{SID}-E002-ai-signals.md"):
            with open(os.path.join(DIR, name), "w") as f:
                f.write("# signals\n")
        _summary()
        assert compute_metrics(SID) == {"epic_count": 2, "critical_path_length": 2}

    def test_longer_strategy_id_sharing_the_prefix_not_counted(self, tmp_dir):
        _epic("E001"); _epic("E001", sid=SID + "1"); _epic("E002", ["E001"], sid=SID + "1")
        assert compute_metrics(SID) == {"epic_count": 1, "critical_path_length": 1}

    def test_dependency_on_missing_epic_ignored(self, tmp_dir):
        _epic("E001"); _epic("E002", ["E001", "E009"])
        assert compute_metrics(SID) == {"epic_count": 2, "critical_path_length": 2}

    def test_cycle_not_computable(self, tmp_dir):
        _epic("E001", ["E002"]); _epic("E002", ["E001"])
        with pytest.raises(MetricsError, match="cycle"):
            compute_metrics(SID)

    def test_cycle_confined_to_a_branch_not_computable(self, tmp_dir):
        # The main plan alone is acyclic; the cycle lives between two branch epics.
        _epic("E001"); _epic("E002", ["E001"])
        _epic("BRANCH-A-E003", ["E001", "BRANCH-A-E004"]); _epic("BRANCH-A-E004", ["BRANCH-A-E003"])
        with pytest.raises(MetricsError, match="cycle"):
            compute_metrics(SID)

    def test_no_epics(self, tmp_dir):
        with pytest.raises(MetricsError, match="no epic files"):
            compute_metrics(SID)

    def test_malformed_epic_yaml(self, tmp_dir):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-E002.md"), "w") as f:
            f.write("---\nepic_id: [unclosed\ndependencies: []\n---\n")
        with pytest.raises(MetricsError, match=f"{SID}-E002.md"):
            compute_metrics(SID)


class TestComputeForStrategy:
    def test_off_by_one_hand_count_is_corrected(self, tmp_dir):
        _epic("E001"); _epic("E002", ["E001"]); _epic("E003", ["E002"])
        path = _summary(epic_count=3, cpl=2, decompose_complete=True)
        assert compute_for_strategy(SID) is True
        data, _ = read_frontmatter(path)
        assert data["critical_path_length"] == 3 and data["epic_count"] == 3
        assert data["decompose_complete"] is True and data["parent_strat"] == SID

    def test_preserves_body_and_other_fields(self, tmp_dir):
        _epic("E001"); _epic("E002", ["E001"])
        path = _summary(epic_count=5, cpl=5, revised=True)
        with open(path, "a") as f:
            f.write("## Dependency DAG\n\nE001 --> E002\n")
        compute_for_strategy(SID)
        data, body = read_frontmatter(path)
        assert data["revised"] is True
        assert "E001 --> E002" in body

    def test_single_epic_triage(self, tmp_dir):
        _epic("E001")
        path = _summary(epic_count=1, cpl=1, triage="below-threshold", triage_rationale="small")
        assert compute_for_strategy(SID) is True
        data, _ = read_frontmatter(path)
        assert (data["epic_count"], data["critical_path_length"]) == (1, 1)

    def test_cycle_leaves_summary_unchanged(self, tmp_dir):
        _epic("E001", ["E002"]); _epic("E002", ["E001"])
        path = _summary(epic_count=2, cpl=2)
        assert compute_for_strategy(SID) is False
        data, _ = read_frontmatter(path)
        assert (data["epic_count"], data["critical_path_length"]) == (2, 2)

    def test_missing_summary_is_not_created(self, tmp_dir):
        _epic("E001")
        assert compute_for_strategy(SID) is False
        assert not os.path.exists(os.path.join(DIR, f"{SID}-decomposition.md"))

    def test_branch_cycle_leaves_summary_unchanged(self, tmp_dir):
        _epic("E001"); _epic("E002", ["E001"])
        _epic("BRANCH-A-E003", ["E001", "BRANCH-A-E004"]); _epic("BRANCH-A-E004", ["BRANCH-A-E003"])
        path = _summary(epic_count=9, cpl=9)
        assert compute_for_strategy(SID) is False
        data, _ = read_frontmatter(path)
        assert (data["epic_count"], data["critical_path_length"]) == (9, 9)

    def test_malformed_summary_yaml_is_reported_not_raised(self, tmp_dir):
        _epic("E001")
        with open(os.path.join(DIR, f"{SID}-decomposition.md"), "w") as f:
            f.write("---\nparent_strat: [unclosed\n---\n")
        assert compute_for_strategy(SID) is False


class TestCli:
    def _run(self, monkeypatch, *ids):
        monkeypatch.setattr(sys, "argv", ["compute_dag_metrics.py", *ids])
        with pytest.raises(SystemExit) as exc:
            compute_dag_metrics.main()
        return exc.value.code

    def test_exit_zero_when_every_strategy_computed(self, tmp_dir, monkeypatch):
        _epic("E001"); _summary()
        assert self._run(monkeypatch, SID) == 0

    def test_one_malformed_strategy_does_not_stop_the_others(self, tmp_dir, monkeypatch):
        bad, good = "RHAISTRAT-9101", "RHAISTRAT-9102"
        with open(os.path.join(DIR, f"{bad}-E001.md"), "w") as f:
            f.write("---\nepic_id: [unclosed\n---\n")
        _summary(sid=bad)
        _epic("E001", sid=good); _epic("E002", ["E001"], sid=good)
        path = _summary(epic_count=2, cpl=1, sid=good)
        assert self._run(monkeypatch, bad, good) == 1
        data, _ = read_frontmatter(path)
        assert data["critical_path_length"] == 2

    def test_usage(self, monkeypatch):
        assert self._run(monkeypatch) == 2


class TestPipelineHook:
    @pytest.mark.parametrize("phase,ids_file", [
        ("DECOMPOSE", "tmp/pipeline-active-ids.txt"),
        ("REVISE_DECOMP", "tmp/pipeline-revise-ids.txt"),
        ("RE_REVISE", "tmp/pipeline-revise-ids.txt"),
    ])
    def test_runs_wherever_ai_scores_run(self, tmp_dir, monkeypatch, phase, ids_file):
        calls = []
        monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda f: calls.append(("ai", f)))
        monkeypatch.setattr(pipeline_state, "_compute_dag_metrics", lambda f: calls.append(("dag", f)))
        pipeline_state.advance({"phase": phase})
        assert ("dag", ids_file) in calls and ("ai", ids_file) in calls

    def test_failure_is_reported_and_the_transition_proceeds(self, tmp_dir, monkeypatch, capsys):
        import subprocess
        os.makedirs("tmp")
        with open("tmp/pipeline-active-ids.txt", "w") as f:
            f.write(SID + "\n")
        monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda f: None)
        monkeypatch.setattr(pipeline_state.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
            a, 1, stdout="", stderr=f"  {SID}: NOT computed, summary left unchanged: cycle\n"))
        nxt, _ = pipeline_state.advance({"phase": "DECOMPOSE"})
        assert nxt == "REVIEW_DECOMP"
        err = capsys.readouterr().err
        assert "NOT computed" in err and "WARNING: compute_dag_metrics.py exited 1" in err

    def test_not_run_on_dry_run(self, tmp_dir, monkeypatch):
        calls = []
        monkeypatch.setattr(pipeline_state, "_compute_dag_metrics", lambda f: calls.append(f))
        monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda f: None)
        pipeline_state.advance({"phase": "DECOMPOSE"}, dry_run=True)
        assert calls == []
