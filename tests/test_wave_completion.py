#!/usr/bin/env python3
"""Tests for process-exit wave completion (#85 competing design).

Covers the SubagentStop hook (attribution + receipt writing) and the
receipt-based wait-for-wave (exit 0/3/4), wave-scoped receipt clearing,
and the phase-skip guards.
"""
import json
import os
import subprocess
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pipeline_state
from pipeline_state import (FINISHED_DIR, _finished, advance,
                            cmd_next_action, cmd_wait_for_wave)

HOOK = os.path.join(os.path.dirname(__file__), "..", "scripts",
                    "subagent_finished_hook.py")


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda *_: None)
    for d in ("tmp", "artifacts/epic-reviews", "artifacts/epic-tasks",
              "artifacts/strat-tasks"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def _run_hook(tmp_path, payload):
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_PROJECT_DIR", "PWD", "OLDPWD")}
    env["CLAUDE_PROJECT_DIR"] = str(tmp_path)
    return subprocess.run(
        [sys.executable, HOOK], input=json.dumps(payload),
        capture_output=True, text=True, env=env, cwd=str(tmp_path))


def _payload(tmp_path, agent_id, prompt_text):
    transcript = tmp_path / "tmp" / f"agent-{agent_id}.jsonl"
    transcript.write_text(json.dumps(
        {"type": "user", "message": {"content": prompt_text}}) + "\n")
    return {"hook_event_name": "SubagentStop", "agent_id": agent_id,
            "agent_transcript_path": str(transcript)}


class TestSubagentStopHook:
    def test_writes_receipt_with_phase_and_id(self, workdir):
        p = _payload(workdir, "a1", "ID=RHAISTRAT-9001\n\nRead"
                     " skills/epic-decompose/prompts/decompose-agent.md"
                     " and follow all instructions exactly.")
        r = _run_hook(workdir, p)
        assert r.returncode == 0, r.stderr
        assert _finished("decompose", "RHAISTRAT-9001")

    def test_all_phase_prompts_map(self, workdir):
        mapping = {"fetch-agent.md": "fetch",
                   "resolve-agent.md": "resolve_repositories",
                   "review-agent.md": "review_decomp",
                   "revise-agent.md": "revise_decomp",
                   "decompose-agent.md": "decompose"}
        for prompt, poll in mapping.items():
            p = _payload(workdir, f"id-{poll}",
                         f"ID=RHAISTRAT-9002\n\nRead"
                         f" skills/epic-decompose/prompts/{prompt}")
            assert _run_hook(workdir, p).returncode == 0
            assert _finished(poll, "RHAISTRAT-9002")

    def test_unattributed_exit_never_satisfies_a_wave(self, workdir):
        p = _payload(workdir, "a2", "no id or prompt file here")
        r = _run_hook(workdir, p)
        assert r.returncode == 0
        assert not any((workdir / FINISHED_DIR).glob("*/RHAISTRAT-*"))
        assert (workdir / FINISHED_DIR / "unattributed" / "a2.json").exists()

    def test_bad_payload_is_swallowed(self, workdir):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(workdir)}
        r = subprocess.run([sys.executable, HOOK], input="not json",
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0  # the hook must never crash the session


def _state(workdir, phase, **extra):
    state = {"phase": phase, "batch": 1, "total_batches": 1,
             "headless": True, "batch_size": 25,
             "start_time": "2026-12-10T00:00:00Z", "retry_cycle": 0,
             "repository_mode": False}
    state.update(extra)
    pipeline_state._save_state(state)
    return state


class TestWaitForWave:
    def _wave(self, workdir, ids, started=None):
        (workdir / "tmp/pipeline-wave-ids.txt").write_text(
            "".join(f"{i}\n" for i in ids))
        return _state(workdir, "DECOMPOSE",
                      **({"wave_started_at": started} if started else {}))

    def test_exit_0_when_all_receipts_present(self, workdir, capsys):
        self._wave(workdir, ["RHAISTRAT-9001", "RHAISTRAT-9002"])
        for i in ("RHAISTRAT-9001", "RHAISTRAT-9002"):
            os.makedirs(f"{FINISHED_DIR}/decompose", exist_ok=True)
            open(f"{FINISHED_DIR}/decompose/{i}", "w").close()
        cmd_wait_for_wave([])
        assert "wave complete" in capsys.readouterr().err

    def test_exit_3_when_receipt_missing(self, workdir, monkeypatch):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        self._wave(workdir, ["RHAISTRAT-9001"])
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 3

    def test_exit_4_on_timeout(self, workdir, monkeypatch):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        monkeypatch.setenv("EPIC_WAVE_TIMEOUT", "60")
        self._wave(workdir, ["RHAISTRAT-9001"],
                   started="2026-12-10T00:00:00Z")
        state = pipeline_state._load_state()
        from datetime import datetime, timezone
        state["wave_started_at"] = datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        state["wave_started_at"] = "2026-12-09T23:00:00Z"  # >60s ago
        pipeline_state._save_state(state)
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 4

    def test_no_wave_started_state_degrades_to_exit_3(self, workdir,
                                                      monkeypatch):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        self._wave(workdir, ["RHAISTRAT-9001"])
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 3


class TestReceiptScoping:
    def test_wave_launch_clears_stale_receipts(self, workdir, capsys):
        """A receipt left by an earlier wave must not satisfy the next one."""
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE")
        os.makedirs(f"{FINISHED_DIR}/decompose", exist_ok=True)
        open(f"{FINISHED_DIR}/decompose/{sid}", "w").close()
        cmd_next_action([])  # emits launch_wave for the pending id
        assert not _finished("decompose", sid)
        out = capsys.readouterr().out
        assert "launch_wave" in out
        state = pipeline_state._load_state()
        assert state["wave_started_at"]

    def test_batch_start_clears_receipts(self, workdir):
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text(
            "RHAISTRAT-9001\n")
        _state(workdir, "BATCH_START")
        os.makedirs(f"{FINISHED_DIR}/decompose", exist_ok=True)
        open(f"{FINISHED_DIR}/decompose/RHAISTRAT-9001", "w").close()
        next_phase, _ = advance(
            {**pipeline_state._load_state(), "batch": 0}, dry_run=False)
        assert next_phase == "FETCH"
        assert not os.path.exists(FINISHED_DIR)


class TestPhaseSkipGuards:
    def test_set_phase_batches_ok(self, workdir):
        _state(workdir, "INIT")
        pipeline_state.cmd_set_phase(["BATCH_START"])

    def test_set_phase_report_only_from_init_with_empty_ids(self, workdir):
        _state(workdir, "INIT")
        (workdir / "tmp/pipeline-all-ids.txt").write_text("")
        pipeline_state.cmd_set_phase(["REPORT"])
        with pytest.raises(SystemExit) as e:
            _state(workdir, "BATCH_START")
            pipeline_state.cmd_set_phase(["REPORT"])
        assert e.value.code == 1

    def test_set_phase_done_refused(self, workdir):
        _state(workdir, "REVIEW_DECOMP")
        with pytest.raises(SystemExit) as e:
            pipeline_state.cmd_set_phase(["DONE"])
        assert e.value.code == 1

    def test_set_refuses_phase_key(self, workdir):
        _state(workdir, "DECOMPOSE")
        with pytest.raises(SystemExit) as e:
            pipeline_state.cmd_set(["phase=DONE"])
        assert e.value.code == 1
