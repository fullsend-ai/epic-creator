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

    @pytest.mark.parametrize("bad_id", ["../../escape", "/tmp/abs-escape",
                                        "a/b", "x" * 129])
    def test_unsafe_agent_id_cannot_escape(self, workdir, bad_id):
        p = {"hook_event_name": "SubagentStop", "agent_id": bad_id}
        r = _run_hook(workdir, p)
        assert r.returncode == 0
        unattributed = workdir / FINISHED_DIR / "unattributed"
        assert (unattributed / "unknown.json").exists()
        assert [f.name for f in unattributed.iterdir()] == ["unknown.json"]
        assert not (workdir / "escape.json").exists()
        assert not os.path.exists("/tmp/abs-escape.json")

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
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=3)
        _receipt(workdir, "decompose", 2, sid)  # older wave's receipt
        cmd_next_action([])  # pending contract, no gen-3 receipt → launch
        state = pipeline_state._load_state()
        assert state["wave_gen"] == 4
        assert not _finished("decompose", sid, 4)
        assert "WAVE=4\n" in capsys.readouterr().out

    def test_exited_without_completing_routes_to_retry(self, workdir,
                                                       capsys):
        """A receipt in the CURRENT gen whose contract is still pending
        routes to the bounded retry instead of relaunching forever."""
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=4)
        _receipt(workdir, "decompose", 4, sid)  # exited, no decomposition
        cmd_next_action([])
        captured = capsys.readouterr()
        assert "routed to the retry cycle" in captured.err
        assert "RHAISTRAT-9001" in (
            workdir / "tmp/pipeline-retry-needed.txt").read_text()
        # No wave relaunches anywhere: the loop runs the routed ID through
        # to the retry collector in the same call.
        assert "ERROR_COLLECT" in captured.out
        assert "launch_wave" not in captured.out

    def test_routed_flag_routes_without_receipt(self, workdir, capsys):
        """A timed-out agent (no receipt) is not relaunched: wait-for-wave
        flagged it, and the flag alone suppresses relaunch."""
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=1)
        pipeline_state._route_ids([sid])
        cmd_next_action([])
        captured = capsys.readouterr()
        assert "already routed" in captured.err
        assert "ERROR_COLLECT" in captured.out  # decomp missing → error
        assert "launch_wave" not in captured.out

    def test_timeout_persists_outstanding(self, workdir, monkeypatch):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        monkeypatch.setenv("EPIC_WAVE_TIMEOUT", "60")
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-wave-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=1,
               wave_started_at="2026-12-09T23:00:00Z")
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 4
        assert sid in (workdir / "tmp/pipeline-retry-needed.txt").read_text()

    @pytest.mark.parametrize("artifact", ["completed", "pending"])
    def test_next_action_refuses_while_wave_outstanding(
            self, workdir, capsys, monkeypatch, artifact):
        """Skipping wait-for-wave must not advance or relaunch: a launched
        agent with no exit receipt keeps the wave open whatever its
        artifacts say."""
        import check_decompose_progress
        monkeypatch.setattr(check_decompose_progress, "check_id",
                            lambda phase, sid: artifact)
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=3)
        cmd_next_action([])  # launches gen 4 (pending) or advances (done)
        state = pipeline_state._load_state()
        if artifact == "completed":
            # Never launched in this phase: artifact-based skip stands.
            assert state["phase"] != "DECOMPOSE"
            return
        assert state["wave_collected"] is False
        capsys.readouterr()
        with pytest.raises(SystemExit) as e:
            cmd_next_action([])  # agents have not exited yet
        assert e.value.code == 1
        assert "wait-for-wave" in capsys.readouterr().err
        assert pipeline_state._load_state()["phase"] == "DECOMPOSE"

    def test_completed_artifact_without_receipt_does_not_advance(
            self, workdir, capsys, monkeypatch):
        """A launched strategy whose artifact completes before its process
        exits is not collected by next-action."""
        import check_decompose_progress
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=0)
        cmd_next_action([])  # launch gen 1
        monkeypatch.setattr(check_decompose_progress, "check_id",
                            lambda phase, s: "completed")
        capsys.readouterr()
        with pytest.raises(SystemExit) as e:
            cmd_next_action([])
        assert e.value.code == 1
        assert pipeline_state._load_state()["phase"] == "DECOMPOSE"

    def test_advance_refuses_while_wave_outstanding(
            self, workdir, capsys, monkeypatch):
        """The public advance command applies the same gate: completed
        artifacts must not move the pipeline past a wave whose agents have
        not exited; once the wave is collected it proceeds."""
        import check_decompose_progress
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=0)
        cmd_next_action([])  # launch gen 1
        monkeypatch.setattr(check_decompose_progress, "check_id",
                            lambda phase, s: "completed")
        capsys.readouterr()
        with pytest.raises(SystemExit) as e:
            pipeline_state.cmd_advance([])
        assert e.value.code == 1
        assert "wait-for-wave" in capsys.readouterr().err
        assert pipeline_state._load_state()["phase"] == "DECOMPOSE"
        _receipt(workdir, "decompose", 1, sid)
        cmd_wait_for_wave([])
        pipeline_state.cmd_advance([])
        assert pipeline_state._load_state()["phase"] != "DECOMPOSE"

    def test_next_action_proceeds_once_wave_exited(
            self, workdir, capsys, monkeypatch):
        """Receipts present (dispatcher skipped the wait but the agents
        exited): the gate releases and the artifact-based flow resumes."""
        import check_decompose_progress
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=0)
        cmd_next_action([])  # launch gen 1
        _receipt(workdir, "decompose", 1, sid)
        monkeypatch.setattr(check_decompose_progress, "check_id",
                            lambda phase, s: "completed")
        cmd_next_action([])
        state = pipeline_state._load_state()
        assert state["phase"] != "DECOMPOSE"
        assert state["wave_collected"] is True

    def test_timeout_collects_wave_and_releases_gate(self, workdir,
                                                     monkeypatch, capsys):
        monkeypatch.setattr(pipeline_state, "WAVE_WAIT_WINDOW", 0.01)
        monkeypatch.setattr(pipeline_state, "WAVE_POLL_INTERVAL", 0.01)
        monkeypatch.setenv("EPIC_WAVE_TIMEOUT", "60")
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=0)
        cmd_next_action([])  # launch gen 1
        pipeline_state._save_state({**pipeline_state._load_state(),
                                    "wave_started_at":
                                    "2026-12-09T23:00:00Z"})
        with pytest.raises(SystemExit) as e:
            cmd_wait_for_wave([])
        assert e.value.code == 4
        assert pipeline_state._load_state()["wave_collected"] is True
        capsys.readouterr()
        cmd_next_action([])  # routed → no refusal, no relaunch
        assert "launch_wave" not in capsys.readouterr().out

    def test_wait_for_wave_exit_0_collects_wave(self, workdir):
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-wave-ids.txt").write_text(sid + "\n")
        _state(workdir, "DECOMPOSE", wave_gen=1, wave_phase="DECOMPOSE",
               wave_collected=False)
        _receipt(workdir, "decompose", 1, sid)
        cmd_wait_for_wave([])
        assert pipeline_state._load_state()["wave_collected"] is True

    def test_batch_done_unions_routed_into_error_decision(self, workdir):
        """A routed strategy with CLEAN artifacts is still retried: the
        plain error rules alone would miss it."""
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        decomp = {"parent_strat": sid, "epic_count": 1,
                  "critical_path_length": 1}
        (workdir / f"artifacts/epic-tasks/{sid}-decomposition.md").write_text(
            "---\n" + yaml.dump(decomp, default_flow_style=False) + "---\n")
        review = {"strat_id": sid, "score": 14, "pass": True,
                  "recommendation": "accept", "issues": []}
        (workdir / f"artifacts/epic-reviews/{sid}-decomp-review.md").write_text(
            "---\n" + yaml.dump(review, default_flow_style=False) + "---\n")
        pipeline_state._route_ids([sid])
        _state(workdir, "BATCH_DONE")  # batch=1/total=1, retry_cycle=0
        next_phase, summary = advance(pipeline_state._load_state(),
                                      dry_run=False)
        assert next_phase == "ERROR_COLLECT"
        assert "errors=1" in summary

    def test_wait_for_wave_is_benign_in_non_agent_phase(self, workdir,
                                                        capsys):
        """A stale wave file at a script/noop phase collects cleanly —
        recovery must not abort over it."""
        (workdir / "tmp/pipeline-wave-ids.txt").write_text("RHAISTRAT-1\n")
        _state(workdir, "REPORT")
        cmd_wait_for_wave([])  # returns 0, no SystemExit
        assert "already collected" in capsys.readouterr().err

    def test_error_collect_unions_routed_ids(self, workdir):
        """The retry batch file carries routed IDs even when their own
        artifacts look clean."""
        sid = "RHAISTRAT-9001"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(sid + "\n")
        (workdir / f"artifacts/epic-tasks/{sid}-decomposition.md").write_text(
            "---\nparent_strat: {0}\nepic_count: 1\ncritical_path_length: 1\n---\n".format(sid))
        review = {"strat_id": sid, "score": 14, "pass": True,
                  "recommendation": "accept", "issues": []}
        (workdir / f"artifacts/epic-reviews/{sid}-decomp-review.md").write_text(
            "---\n" + yaml.dump(review, default_flow_style=False) + "---\n")
        pipeline_state._route_ids([sid])
        state = _state(workdir, "ERROR_COLLECT")
        r = subprocess.run(
            [sys.executable, os.path.join(
                os.path.dirname(__file__), "..", "scripts",
                "error_collect.py")],
            cwd=os.getcwd(), capture_output=True, text=True)
        assert "ERRORS=1" in r.stdout, r.stdout + r.stderr
        assert (workdir / "tmp/pipeline-retry-ids.txt").read_text().strip() == sid
        assert pipeline_state._load_state()["retry_cycle"] == 1

    def test_batch_start_clears_receipts_but_keeps_routes(self, workdir):
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text(
            "RHAISTRAT-9001\n")
        _state(workdir, "BATCH_START")
        _receipt(workdir, "decompose", 4, "RHAISTRAT-9001")
        pipeline_state._route_ids(["RHAISTRAT-9001"])
        next_phase, _ = advance(
            {**pipeline_state._load_state(), "batch": 0}, dry_run=False)
        assert next_phase == "FETCH"
        assert not os.path.exists(FINISHED_DIR)
        # Routes are run-scoped: an earlier batch's route must survive.
        assert "RHAISTRAT-9001" in (
            workdir / "tmp/pipeline-retry-needed.txt").read_text()

    def test_route_from_batch_one_is_retried_after_batch_two(self, workdir):
        """Two batches: batch 1's strategy has a decomposition but no review
        and was routed as exited-incomplete. Starting batch 2 must not erase
        the route, and BATCH_DONE → ERROR_COLLECT must still retry it."""
        s1, s2 = "RHAISTRAT-9001", "RHAISTRAT-9002"
        (workdir / "tmp/pipeline-all-ids.txt").write_text(f"{s1}\n{s2}\n")
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text(s1 + "\n")
        (workdir / "tmp/pipeline-batch-2-ids.txt").write_text(s2 + "\n")
        review = {"strat_id": s2, "score": 14, "pass": True,
                  "recommendation": "accept", "issues": []}
        for sid in (s1, s2):
            (workdir / f"artifacts/epic-tasks/{sid}-decomposition.md"
             ).write_text(f"---\nparent_strat: {sid}\nepic_count: 1\n"
                          "critical_path_length: 1\n---\n")
        (workdir / f"artifacts/epic-reviews/{s2}-decomp-review.md"
         ).write_text("---\n" + yaml.dump(review) + "---\n")
        # Batch 1 finishes with s1 routed (reviewer exited, no review).
        pipeline_state._route_ids([s1])
        _state(workdir, "BATCH_DONE", batch=1, total_batches=2)
        nxt, _ = advance(pipeline_state._load_state(), dry_run=False)
        assert nxt == "BATCH_START"
        _state(workdir, "BATCH_START", batch=1, total_batches=2)
        nxt, _ = advance(pipeline_state._load_state(), dry_run=False)
        assert nxt == "FETCH"
        # Batch 2 completes cleanly; s1's route is still there.
        _state(workdir, "BATCH_DONE", batch=2, total_batches=2)
        nxt, summary = advance(pipeline_state._load_state(), dry_run=False)
        assert nxt == "ERROR_COLLECT"
        assert "errors=1" in summary
        r = subprocess.run(
            [sys.executable, os.path.join(
                os.path.dirname(__file__), "..", "scripts",
                "error_collect.py")],
            cwd=os.getcwd(), capture_output=True, text=True)
        assert "ERRORS=1" in r.stdout, r.stdout + r.stderr
        assert (workdir / "tmp/pipeline-retry-ids.txt"
                ).read_text().strip() == s1
        # Consumed: the retry batch starts with no stale routes.
        assert not os.path.exists("tmp/pipeline-retry-needed.txt")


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
