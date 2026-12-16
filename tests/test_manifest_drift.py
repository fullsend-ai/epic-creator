#!/usr/bin/env python3
"""Tests for the validated-state drift check (scripts/pipeline_state.py).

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
    assert os.path.exists(pipeline_state.MANIFEST_FILE)
    with open(pipeline_state.MANIFEST_FILE) as f:
        manifest = json.load(f)
    assert SID in manifest
    assert any(p.endswith(f"{SID}-E001.md") for p in manifest[SID])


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
    problems = pipeline_state.verify_validated_state()
    assert problems and any("modified" in p for p in problems)


def test_deleted_and_created_detected(tmp_dir):
    path = _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    os.remove(path)
    problems = pipeline_state.verify_validated_state()
    assert any("deleted" in p for p in problems)
    _epic("E002")
    problems = pipeline_state.verify_validated_state()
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
    os.remove(pipeline_state.MANIFEST_FILE)
    state["phase"] = "REPORT"
    state["announce_complete"] = False
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance(state)
    assert exc.value.code == 1
    assert "no validated-state manifest" in capsys.readouterr().err


def test_done_blocked_when_all_ids_file_missing_and_no_manifest(
        tmp_dir, monkeypatch, capsys):
    """No manifest and no IDs file: discovery never ran — not a clean
    zero-strategy run. DONE must stay blocked."""
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    os.remove("tmp/pipeline-all-ids.txt")
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance(
            {"phase": "REPORT", "announce_complete": False})
    assert exc.value.code == 1
    assert "IDs file" in capsys.readouterr().err


def test_done_blocked_when_manifest_lacks_all_ids_entry(
        tmp_dir, monkeypatch, capsys):
    """Manifest exists but lacks a strategy from all-ids: that strategy
    would go entirely unchecked through DONE."""
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    with open("tmp/pipeline-manifest.json", "w") as f:
        f.write(json.dumps({OTHER: {}}))
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance(
            {"phase": "REPORT", "announce_complete": False})
    assert exc.value.code == 1
    assert SID in capsys.readouterr().err


def test_done_blocked_when_manifest_empty_for_non_empty_run(
        tmp_dir, monkeypatch, capsys):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    with open("tmp/pipeline-manifest.json", "w") as f:
        f.write("{}")
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance(
            {"phase": "REPORT", "announce_complete": False})
    assert exc.value.code == 1
    assert "missing" in capsys.readouterr().err


def test_dry_run_records_nothing(tmp_dir):
    _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1}, dry_run=True)
    assert not os.path.exists(pipeline_state.MANIFEST_FILE)


def test_pipeline_rewrites_absorbed_into_baseline(tmp_dir, monkeypatch):
    """The scoring transition rewrites epic frontmatter; the manifest records
    the result, so the pipeline's own writes must not trip the drift gate."""
    monkeypatch.syspath_prepend(
        os.path.join(os.path.dirname(__file__), "..", "scripts"))
    import compute_ai_scores

    epic_dir = "artifacts/epic-tasks"
    signals = {k: 1 for k in (
        "change_specificity", "pattern_precedent", "adapter_pattern",
        "existing_foundation", "open_questions", "external_dependency",
        "human_process_gates", "repo_access", "architecture_claims")}
    with open(f"{epic_dir}/{SID}-E001.md", "w") as f:
        f.write("---\n"
                f"epic_id: {SID}-E001\n"
                f"parent_strat: {SID}\n"
                "type: Implementation\n"
                "title: test epic\n"
                "component: model-serving\n"
                "team: model-serving\n"
                "priority: P1\n"
                "ai_implementability_score: null\n"
                "ai_implementability: null\n"
                "ai_signals:\n")
        for k, v in signals.items():
            f.write(f"  {k}: {v}\n")
        f.write("---\n\n# E001\n")
    with open(f"{epic_dir}/{SID}-decomposition.md", "w") as f:
        f.write("---\n"
                f"parent_strat: {SID}\n"
                "epic_count: 1\n"
                "critical_path_length: 1\n"
                "decompose_complete: true\n"
                "---\n\n")
    monkeypatch.setattr(pipeline_state, "_compute_ai_scores",
                        lambda ids_file: compute_ai_scores.compute_for_strategy(SID))
    monkeypatch.setattr(pipeline_state, "_compute_dag_metrics",
                        lambda ids_file: None)
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    import yaml
    with open(f"{epic_dir}/{SID}-E001.md") as f:
        fm = yaml.safe_load(f.read().split("---", 2)[1])
    assert fm["ai_implementability_score"] is not None, "scoring path never ran"
    assert pipeline_state.advance(
        {"phase": "REPORT", "announce_complete": False})[0] == "DONE"


def test_new_branch_file_for_consumed_id_blocks_done(tmp_dir, monkeypatch, capsys):
    path = _epic()
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    with open(f"artifacts/epic-tasks/{SID}-BRANCH-A-E002.md", "w") as f:
        f.write("# branch\n")
    with pytest.raises(SystemExit) as exc:
        pipeline_state.advance({"phase": "REPORT", "announce_complete": False})
    assert exc.value.code == 1
    assert "late writer detected" in capsys.readouterr().err


def test_stray_file_not_for_consumed_id_is_fine(tmp_dir, monkeypatch):
    monkeypatch.setattr(pipeline_state, "_verify_run_report", lambda state: None)
    _epic()
    pipeline_state.advance({"phase": "DECOMPOSE", "total_batches": 1})
    with open("artifacts/epic-tasks/stray-note.txt", "w") as f:
        f.write("not mine\n")
    assert pipeline_state.advance(
        {"phase": "REPORT", "announce_complete": False})[0] == "DONE"
