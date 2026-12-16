#!/usr/bin/env python3
"""Tests for the #146 validated-state drift check (scripts/pipeline_state.py).

At each agent phase's consumption the pipeline records sha256 of the
consumed IDs' files; at REPORT → DONE the manifest is compared and any
drift blocks DONE with exit 1 — a late writer can't ship an artifact
nobody re-reviewed.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pipeline_state

SID = "RHAISTRAT-9102"
OTHER = "RHAISTRAT-9103"
DIRS = ("artifacts/strat-tasks", "artifacts/epic-tasks",
        "artifacts/epic-reviews", "artifacts/repo-resolution")


@pytest.fixture
def tmp_dir(tmp_path, monkeypatch):
    orig = os.getcwd()
    os.chdir(tmp_path)
    for d in DIRS:
        os.makedirs(d)
    os.makedirs("tmp")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(SID + "\n")
    with open("tmp/pipeline-active-ids.txt", "w") as f:
        f.write(SID + "\n")
    monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda *a, **k: None)
    monkeypatch.setattr(pipeline_state, "_compute_dag_metrics", lambda *a, **k: None)
    yield tmp_path
    os.chdir(orig)


def _epic(name="E001", body="# epic\n"):
    path = os.path.join("artifacts/epic-tasks", f"{SID}-{name}.md")
    with open(path, "w") as f:
        f.write(body)
    return path


def test_advance_records_manifest_on_agent_phase_exit(tmp_dir):
    _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    assert os.path.exists(pipeline_state.STATE_MANIFEST_FILE)
    manifest = json.load(open(pipeline_state.STATE_MANIFEST_FILE))
    assert SID in manifest
    assert any(p.endswith(f"{SID}-E001.md") for p in manifest[SID])


def _consume_both(tmp_dir):
    """Both strategies consumed at DECOMPOSE, as a real run would."""
    for sid in (SID, OTHER):
        os.makedirs(os.path.dirname(f"artifacts/epic-tasks/{sid}-E001.md"),
                    exist_ok=True)
        with open(f"artifacts/epic-tasks/{sid}-E001.md", "w") as f:
            f.write("# epic\n")
    with open("tmp/pipeline-active-ids.txt", "w") as f:
        f.write(SID + "\n" + OTHER + "\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(SID + "\n" + OTHER + "\n")
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})


def _cap_cleanup(remove_set, rerecord=True):
    """The cap block in next-action: stub, quarantine, re-record (if bool)."""
    for sid in remove_set:
        pipeline_state._record_cap_stub(sid, "DECOMPOSE")
    if rerecord:
        pipeline_state._record_manifest(remove_set)


def test_cap_cleanup_rerecord_keeps_done_green(tmp_dir, monkeypatch):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    _consume_both(tmp_dir)
    _cap_cleanup({OTHER}, rerecord=True)
    # Only SID advances past REVIEW; OTHER was capped and removed.
    with open("tmp/pipeline-active-ids.txt", "w") as f:
        f.write(SID + "\n")
    assert pipeline_state.advance(
        {"phase": "REPORT", "announce_complete": False})[0] == "DONE"


def test_cap_cleanup_without_rerecord_blocks_done(tmp_dir, monkeypatch, capsys):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    _consume_both(tmp_dir)
    _cap_cleanup({OTHER}, rerecord=False)
    with open("tmp/pipeline-active-ids.txt", "w") as f:
        f.write(SID + "\n")
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance({"phase": "REPORT", "announce_complete": False})
    assert exc.value.code == 1
    assert "late writer detected" in capsys.readouterr().err


def test_init_removes_previous_manifest(tmp_dir):
    with open("tmp/pipeline-manifest.json", "w") as f:
        f.write('{"stale": {}}')
    with open("tmp/pipeline-manifest.json.tmp", "w") as f:
        f.write("partial")
    pipeline_state.cmd_init([])
    assert not os.path.exists("tmp/pipeline-manifest.json")
    assert not os.path.exists("tmp/pipeline-manifest.json.tmp")


def test_drift_detected_after_consumption(tmp_dir):
    path = _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    with open(path, "a") as f:
        f.write("tampered\n")
    problems = pipeline_state._verify_validated_state()
    assert problems and any("modified" in p for p in problems)


def test_deleted_and_created_detected(tmp_dir):
    path = _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    os.remove(path)
    problems = pipeline_state._verify_validated_state()
    assert any("deleted" in p for p in problems)
    _epic("E002")
    problems = pipeline_state._verify_validated_state()
    assert any("created" in p for p in problems)


def test_report_to_done_passes_clean(tmp_dir, monkeypatch):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    assert pipeline_state.advance(
        {"phase": "REPORT", "announce_complete": False})[0] == "DONE"


def test_report_to_done_blocked_on_drift(tmp_dir, monkeypatch, capsys):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    path = _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    with open(path, "a") as f:
        f.write("tampered\n")
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance({"phase": "REPORT", "announce_complete": False})
    assert exc.value.code == 1
    assert "late writer detected" in capsys.readouterr().err


def test_zero_strategy_passes_without_manifest(tmp_dir, monkeypatch):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write("")
    assert pipeline_state.advance(
        {"phase": "REPORT", "announce_complete": False})[0] == "DONE"


def test_missing_manifest_after_consumption_blocks(tmp_dir, monkeypatch, capsys):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    _epic()
    state = {"phase": "DECOMPOSE", "total_batches": 1}
    pipeline_state.advance(state)
    assert state["validated_manifest"] is True
    os.remove(pipeline_state.STATE_MANIFEST_FILE)
    state["phase"] = "REPORT"
    state["announce_complete"] = False
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance(state)
    assert exc.value.code == 1
    assert "no validated-state manifest" in capsys.readouterr().err


def test_direct_to_done_without_consumption_passes(tmp_dir, monkeypatch):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    assert pipeline_state.advance(
        {"phase": "REPORT", "announce_complete": False})[0] == "DONE"


def test_dry_run_records_nothing(tmp_dir):
    _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1}, dry_run=True)
    assert not os.path.exists(pipeline_state.STATE_MANIFEST_FILE)
