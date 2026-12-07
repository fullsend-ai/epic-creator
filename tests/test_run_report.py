#!/usr/bin/env python3
"""Tests for scripts/generate_run_report.py, including zero-strategy runs."""
import os
import subprocess
import sys

import pytest
import yaml

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
START = "2026-05-04T12:00:00Z"
REPORT = "artifacts/decompose-runs/2026-05-04T12-00-00Z.yaml"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # The pipeline runs scripts by the relative path scripts/<name>.py.
    (tmp_path / "scripts").symlink_to(SCRIPTS)
    (tmp_path / "tmp").mkdir()
    return tmp_path


def _env():
    env = dict(os.environ)
    env.pop("EPIC_CREATOR_REPOSITORY_MODE", None)
    return env


def _run(script, *args):
    return subprocess.run(
        [sys.executable, f"scripts/{script}", *args],
        capture_output=True, text=True, env=_env())


def _report(workdir):
    return yaml.safe_load((workdir / REPORT).read_text())


def test_empty_ids_file_writes_empty_report(workdir):
    (workdir / "tmp/pipeline-all-ids.txt").write_text("")
    result = _run("generate_run_report.py", "--start-time", START)
    assert result.returncode == 0, result.stderr
    report = _report(workdir)
    assert report["started"] == START
    assert report["total"] == 0
    assert report["results"] == []


def test_missing_ids_file_still_fails(workdir):
    result = _run("generate_run_report.py", "--start-time", START)
    assert result.returncode == 1
    assert "No IDs to report on" in result.stderr
    assert not (workdir / "artifacts/decompose-runs").exists()


def test_ids_from_file_are_reported(workdir):
    (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-9001\n")
    decomp = workdir / "artifacts/epic-tasks/RHAISTRAT-9001-decomposition.md"
    decomp.parent.mkdir(parents=True)
    decomp.write_text("---\nparent_strat: RHAISTRAT-9001\nepic_count: 3\n---\nbody\n")
    result = _run("generate_run_report.py", "--start-time", START)
    assert result.returncode == 0, result.stderr
    report = _report(workdir)
    assert report["total"] == 1
    assert report["results"] == [
        {"strat_id": "RHAISTRAT-9001", "status": "decomposed", "epic_count": 3}]


def test_explicit_ids_override_file(workdir):
    (workdir / "tmp/pipeline-all-ids.txt").write_text("")
    result = _run("generate_run_report.py", "--start-time", START, "RHAISTRAT-9002")
    assert result.returncode == 0, result.stderr
    assert _report(workdir)["results"] == [
        {"strat_id": "RHAISTRAT-9002", "status": "missing"}]


def test_zero_strategy_pipeline_reaches_done_with_report(workdir):
    assert _run("pipeline_state.py", "init").returncode == 0
    (workdir / "tmp/pipeline-all-ids.txt").write_text("")
    assert _run("pipeline_state.py", "set-phase", "REPORT").returncode == 0

    action = _run("pipeline_state.py", "next-action")
    assert action.returncode == 0, action.stderr
    assert yaml.safe_load(action.stdout)["action"] == "run_script"

    run = _run("pipeline_state.py", "run-phase")
    assert run.returncode == 0, run.stderr

    action = _run("pipeline_state.py", "next-action")
    assert action.returncode == 0, action.stderr
    assert yaml.safe_load(action.stdout)["action"] == "done"

    state = yaml.safe_load((workdir / "tmp/pipeline-state.yaml").read_text())
    assert state["phase"] == "DONE"
    ts = state["start_time"].replace(":", "-")
    report = yaml.safe_load(
        (workdir / f"artifacts/decompose-runs/{ts}.yaml").read_text())
    assert report["total"] == 0
    assert report["results"] == []


def test_failed_discovery_does_not_produce_report(workdir):
    # A failed fetch removes the IDs file; REPORT must then fail, not write
    # an empty report.
    assert _run("pipeline_state.py", "init").returncode == 0
    assert _run("pipeline_state.py", "set-phase", "REPORT").returncode == 0
    run = _run("pipeline_state.py", "run-phase")
    assert run.returncode != 0
    assert not (workdir / "artifacts/decompose-runs").exists()
