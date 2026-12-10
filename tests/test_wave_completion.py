#!/usr/bin/env python3
"""Tests for process-exit wave completion (#85 competing design).

Covers the SubagentStop hook (first-message attribution, wave-generation
scoping, hardened payloads) and the receipt-based wait-for-wave (exit codes
0/3/4, receipts winning over the deadline, stale-generation isolation),
routed-to-retry for exited-but-incomplete agents, and the phase-skip guards.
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

PROMPTS = {"fetch-agent.md": "fetch",
           "resolve-agent.md": "resolve_repositories",
           "decompose-agent.md": "decompose",
           "review-agent.md": "review_decomp",
           "revise-agent.md": "revise_decomp"}


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda *_: None)
    for d in ("tmp", "artifacts/epic-reviews", "artifacts/epic-tasks",
              "artifacts/strat-tasks"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def _run_hook(tmp_path, payload, raw=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_PROJECT_DIR", "PWD", "OLDPWD")}
    env["CLAUDE_PROJECT_DIR"] = str(tmp_path)
    return subprocess.run(
        [sys.executable, HOOK], input=raw if raw is not None else
        json.dumps(payload),
        capture_output=True, text=True, env=env, cwd=str(tmp_path))


def _payload(tmp_path, agent_id, prompt_text, first_line=None):
    transcript = tmp_path / "tmp" / f"agent-{agent_id}.jsonl"
    line = first_line if first_line is not None else json.dumps(
        {"type": "user", "message": {"content": prompt_text}})
    transcript.write_text(line + "\n")
    return {"hook_event_name": "SubagentStop", "agent_id": agent_id,
            "agent_transcript_path": str(transcript)}


def _receipt(workdir, poll, gen, sid):
    path = workdir / FINISHED_DIR / poll / str(gen) / sid
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


class TestSubagentStopHook:
    def test_writes_generation_scoped_receipt(self, workdir):
        p = _payload(workdir, "a1", "WAVE=1\nID=RHAISTRAT-9001\n\nRead"
                     " skills/epic-decompose/prompts/decompose-agent.md"
                     " and follow all instructions exactly.")
        r = _run_hook(workdir, p)
        assert r.returncode == 0, r.stderr
        assert _finished("decompose", "RHAISTRAT-9001", 1)

    @pytest.mark.parametrize("prompt,poll", PROMPTS.items())
    def test_all_phase_prompts_map(self, workdir, prompt, poll):
        p = _payload(workdir, f"id-{poll}",
                     f"WAVE=2\nID=RHAISTRAT-9002\n\nRead"
                     f" skills/epic-decompose/prompts/{prompt}")
        assert _run_hook(workdir, p).returncode == 0
        assert _finished(poll, "RHAISTRAT-9002", 2)

    def test_missing_wave_var_is_unattributed(self, workdir):
        p = _payload(workdir, "a3", "ID=RHAISTRAT-9001\n\nRead"
                     " skills/epic-decompose/prompts/decompose-agent.md")
        r = _run_hook(workdir, p)
        assert r.returncode == 0
        assert (workdir / FINISHED_DIR / "unattributed" / "a3.json").exists()

    def test_only_first_message_counts(self, workdir):
        """Later lines (tool output, assistant text) never attribute."""
        first = json.dumps({"type": "user", "message": {"content": "do a"}})
        p = _payload(workdir, "a4", "ignored", first_line=first)
        (workdir / "tmp" / "agent-a4.jsonl").write_text(
            first + "\n"
            + json.dumps({"type": "tool_result", "content":
                          "WAVE=5 ID=RHAISTRAT-9009 decompose-agent.md"})
            + "\n")
        r = _run_hook(workdir, p)
        assert r.returncode == 0
        assert (workdir / FINISHED_DIR / "unattributed" / "a4.json").exists()

    def test_non_object_json_event(self, workdir):
        r = _run_hook(workdir, None, raw='[1, 2, 3]')
        assert r.returncode == 0

    def test_missing_transcript_path(self, workdir):
        r = _run_hook(workdir, {"hook_event_name": "SubagentStop",
                                "agent_id": "a5"})
        assert r.returncode == 0
        assert (workdir / FINISHED_DIR / "unattributed" / "a5.json").exists()

    def test_unreadable_transcript_is_unattributed(self, workdir):
        p = {"hook_event_name": "SubagentStop", "agent_id": "a6",
             "agent_transcript_path": "not-a-json-line.jsonl"}
        (workdir / "not-a-json-line.jsonl").write_text("oops\n")
        r = _run_hook(workdir, p)
        assert r.returncode == 0
        assert (workdir / FINISHED_DIR / "unattributed" / "a6.json").exists()


def _state(workdir, phase, **extra):
    state = {"phase": phase, "batch": 1, "total_batches": 1,
             "headless": True, "batch_size": 25,
             "start_time": "2026-12-10T00:00:00Z", "retry_cycle": 0,
             "repository_mode": False, "wave_gen": 1}
    state.update(extra)
    pipeline_state._save_state(state)
    return state


class TestWaitForWave:
    def _wave(self, workdir, ids, gen=1, started=None):
        (workdir / "tmp/pipeline-wave-ids.txt").write_text(
            "".join(f"{i}\n" for i in ids))
        return _state(workdir, "DECOMPOSE", wave_gen=gen,
                      **({"wave_started_at": started} if started else {}))

    def test_exit_0_when_all_generation_receipts_present(self, workdir,
                                                         capsys):
        self._wave(workdir, ["RHAISTRAT-9001", "RHAISTRAT-9002"], gen=1)
        _receipt(workdir, "decompose", 1, "RHAISTRAT-9001")
        _receipt(workdir, "decompose", 1, "RHAISTRAT-9002")
        cmd_wait_for_wave([])
        assert "wave complete" in capsys.readouterr().err

    def test_stale_generation_receipt_does_not_release(self, workdir,
                                                       monkeypatch):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        self._wave(workdir, ["RHAISTRAT-9001"], gen=2)
        _receipt(workdir, "decompose", 1, "RHAISTRAT-9001")  # old wave
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 3

    def test_exit_4_on_timeout(self, workdir, monkeypatch):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        monkeypatch.setenv("EPIC_WAVE_TIMEOUT", "60")
        self._wave(workdir, ["RHAISTRAT-9001"],
                   started="2026-12-09T23:00:00Z")  # >60s ago
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 4

    def test_receipt_landing_in_final_poll_wins_over_deadline(
            self, workdir, monkeypatch):
        """A late-but-present receipt is success, never a timeout."""
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.02)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.05)
        monkeypatch.setenv("EPIC_WAVE_TIMEOUT", "1")
        self._wave(workdir, ["RHAISTRAT-9001"],
                   started="2026-12-09T23:00:00Z")

        def late_receipt(_):
            _receipt(workdir, "decompose", 1, "RHAISTRAT-9001")
            return 0.05
        monkeypatch.setattr(pipeline_state.time, "sleep", late_receipt)
        cmd_wait_for_wave([])  # exit 0, not SystemExit(4)

    def test_no_wave_started_state_degrades_to_exit_3(self, workdir,
                                                      monkeypatch):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        self._wave(workdir, ["RHAISTRAT-9001"])
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 3


class TestLaunchSemantics:
    def test_launch_assigns_new_generation_and_wave_var(self, workdir,
                                                        capsys):
        """A relaunched wave's receipts land in a new generation."""
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=3)
        _receipt(workdir, "decompose", 3, sid)
        cmd_next_action([])  # pending contract, no gen-4 receipt → launch
        state = pipeline_state._load_state()
        assert state["wave_gen"] == 4
        assert not _finished("decompose", sid, 4)
        assert "WAVE=4\n" in capsys.readouterr().out

    def test_exited_without_completing_routes_to_retry(self, workdir,
                                                       capsys):
        """A receipt in the CURRENT gen whose contract is still pending
        routes to BATCH_DONE's retry instead of relaunching forever."""
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=4)
        _receipt(workdir, "decompose", 4, sid)  # exited, no decomposition
        cmd_next_action([])
        captured = capsys.readouterr()
        assert "routed to the retry cycle" in captured.err
        # Phase advanced past DECOMPOSE: the next wave is the review.
        assert "REVIEW_DECOMP" in captured.out

    def test_batch_start_clears_receipts(self, workdir):
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text(
            "RHAISTRAT-9001\n")
        _state(workdir, "BATCH_START")
        _receipt(workdir, "decompose", 4, "RHAISTRAT-9001")
        next_phase, _ = advance(
            {**pipeline_state._load_state(), "batch": 0}, dry_run=False)
        assert next_phase == "FETCH"
        assert not os.path.exists(FINISHED_DIR)


class TestPhaseSkipGuards:
    def test_set_phase_batches_starts_a_fresh_run_only(self, workdir):
        _state(workdir, "INIT")
        pipeline_state.cmd_set_phase(["BATCH_START"])
        _state(workdir, "DECOMPOSE")
        with pytest.raises(SystemExit) as e:
            pipeline_state.cmd_set_phase(["BATCH_START"])
        assert e.value.code == 1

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
