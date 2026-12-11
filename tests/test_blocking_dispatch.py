#!/usr/bin/env python3
"""Tests for the #85 blocking-dispatch additions to pipeline_state.

Covers the runtime-concurrency cap in wave sizing, the phase-entry stamp that
anchors the freshness floor, the floor's scoping (revisiting phases only —
preloaded FETCH inputs must count, the eval harness provisions them before
init), the phase-jump guard, and the bounded relaunch of pending strategies.
"""
import os
import sys
import time
from datetime import datetime

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pipeline_state
from pipeline_state import (
    DEFAULT_SUBAGENT_CAP,
    MAX_LAUNCH_ATTEMPTS,
    PHASE_CONFIG,
    _stamp_phase_entry,
    _subagent_cap,
)

SID = "RHAISTRAT-777"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Score computation shells out to scripts/ relative to cwd; not under test.
    monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda *_: None)
    monkeypatch.setattr(pipeline_state, "_compute_dag_metrics", lambda *_: None)
    for d in ("tmp", "artifacts/epic-reviews", "artifacts/epic-tasks"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def _wave_size(state, config):
    """The sizing formula used in next-action and get-phase-config, pinned
    here so the test locks the cap's effect rather than one call site."""
    n_parallel = len(config.get("parallel", []))
    max_concurrent = int(state.get("batch_size", 25))
    return max(1, min(max_concurrent, _subagent_cap()) // (1 + n_parallel))


def test_subagent_cap_default(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", raising=False)
    assert _subagent_cap() == DEFAULT_SUBAGENT_CAP


def test_subagent_cap_env_override(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "3")
    assert _subagent_cap() == 3


def test_subagent_cap_rejects_garbage(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "many")
    assert _subagent_cap() == DEFAULT_SUBAGENT_CAP


def test_wave_size_local_formula_handles_parallel_configs(monkeypatch):
    # No PHASE_CONFIG entry declares "parallel" today, so the
    # production-driven test below cannot reach the division; this pins
    # the formula's parallel case directly. When a phase gains a parallel
    # partner, delete this and drive it through cmd_get_phase_config.
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "3")
    config = {"parallel": ["review"]}
    assert _wave_size({"batch_size": 25}, config) == 1


def test_wave_size_production_sites_respect_the_cap(
        workdir, monkeypatch, capsys):
    """The cap must bind the real sizing, not a test-local copy of it:
    get-phase-config plans the wave, next-action emits it."""
    from pipeline_state import cmd_get_phase_config
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "3")
    pipeline_state._save_state(
        {"phase": "DECOMPOSE", "batch": 1, "total_batches": 1,
         "batch_size": 25})
    cmd_get_phase_config([])
    assert yaml.safe_load(capsys.readouterr().out)["wave_size"] == 3
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "20")
    pipeline_state._save_state(
        {"phase": "DECOMPOSE", "batch": 1, "total_batches": 1,
         "batch_size": 4})
    cmd_get_phase_config([])
    assert yaml.safe_load(capsys.readouterr().out)["wave_size"] == 4

    # next-action: more pending IDs than the cap -> the emitted wave is
    # cut to the cap, not to the batch size.
    import check_decompose_progress as cdp
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "3")
    _agent_phase_harness(workdir, "RE_REVIEW")
    ids = [f"RHAISTRAT-77{i}" for i in range(5)]
    with open("tmp/pipeline-revise-ids.txt", "w") as f:
        f.write("\n".join(ids) + "\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write("\n".join(ids) + "\n")
    pipeline_state.cmd_next_action([])
    out = yaml.safe_load(capsys.readouterr().out)
    assert out["action"] == "launch_wave"
    assert len(out["agents"]) == 3


def test_phase_entry_stamp_written_once_per_phase(workdir, monkeypatch):
    real_datetime = datetime
    counter = {"n": 0}

    class SteppingDatetime:
        """One-second steps so the re-stamp is observable at string level."""

        @staticmethod
        def now(tz=None):
            counter["n"] += 1
            return real_datetime(2026, 12, 11, 0, 0, counter["n"], tzinfo=tz)

    monkeypatch.setattr(pipeline_state, "datetime", SteppingDatetime)
    ns_call = {"n": 0}

    def stepping_ns():
        ns_call["n"] += 1
        return 10 if ns_call["n"] == 1 else 20

    monkeypatch.setattr(pipeline_state.time, "time_ns", stepping_ns)
    state = {"phase": "RE_REVIEW"}
    first = _stamp_phase_entry(state)
    assert first == 10
    again = _stamp_phase_entry({"phase": "RE_REVIEW",
                                "phase_entry_for": "RE_REVIEW",
                                "phase_entry_ns": 10})
    assert again == 10
    state["phase"] = "RE_REVISE"
    later = _stamp_phase_entry(state)
    assert later == 20
    assert state["phase_entry_for"] == "RE_REVISE"
    assert state["launch_attempts"] == {}


def _agent_phase_harness(workdir, phase):
    """State + ids + complete artifacts for driving cmd_next_action."""
    config = PHASE_CONFIG[phase]
    state = {"phase": phase, "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open(config.get("ids_file", "tmp/pipeline-active-ids.txt"),
              "w") as f:
        f.write(f"{SID}\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{SID}\n")
    paths = {
        "fetch": ("artifacts/strat-tasks", f"{SID}.md", {"parent_strat": SID}),
        "decompose": ("artifacts/epic-tasks", f"{SID}-decomposition.md",
                      {"parent_strat": SID, "epic_count": 1,
                       "critical_path_length": 1, "decompose_complete": True}),
        "review_decomp": ("artifacts/epic-reviews",
                          f"{SID}-decomp-review.md",
                          {"strat_id": SID, "score": 3, "pass": True}),
        "revise_decomp": ("artifacts/epic-tasks", f"{SID}-decomposition.md",
                          {"parent_strat": SID, "revised": False}),
    }
    for pphase in [config.get("poll_phase")] + [
            par.get("poll_phase") for par in config.get("parallel", [])]:
        if not pphase:
            continue
        d, name, fm = paths[pphase]
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "w") as f:
            f.write("---\n" + yaml.dump(fm) + "---\nbody\n")


def test_set_phase_rejects_phase_jumps(workdir):
    from pipeline_state import cmd_set, cmd_set_phase, _load_state
    _agent_phase_harness(workdir, "DECOMPOSE")
    for target in ("DONE", "REPORT", "BATCH_DONE"):
        with pytest.raises(SystemExit) as e:
            cmd_set_phase([target])
        assert e.value.code == 1
        assert _load_state()["phase"] == "DECOMPOSE"
    with pytest.raises(SystemExit) as e:
        cmd_set(["phase=DONE"])
    assert e.value.code == 1
    assert _load_state()["phase"] == "DECOMPOSE"


def test_set_phase_batch_start_rejected_outside_init(workdir):
    from pipeline_state import cmd_set_phase, _load_state
    _agent_phase_harness(workdir, "REVIEW_DECOMP")
    before = dict(_load_state())
    with pytest.raises(SystemExit) as e:
        cmd_set_phase(["BATCH_START"])
    assert e.value.code == 1
    assert _load_state() == before


def test_set_phase_batch_start_allowed_from_init(workdir):
    from pipeline_state import cmd_set_phase
    pipeline_state._save_state(
        {"phase": "INIT", "batch": 0, "total_batches": 1, "batch_size": 25})
    cmd_set_phase(["BATCH_START"])
    assert pipeline_state._load_state()["phase"] == "BATCH_START"


def test_set_phase_report_allowed_for_zero_strategy_run(workdir):
    from pipeline_state import cmd_set_phase
    state = {"phase": "INIT", "batch": 0, "total_batches": 1, "batch_size": 25}
    pipeline_state._save_state(state)
    with open("tmp/pipeline-all-ids.txt", "w"):
        pass
    cmd_set_phase(["REPORT"])
    assert pipeline_state._load_state()["phase"] == "REPORT"


def test_set_phase_report_rejected_when_ids_exist(workdir):
    from pipeline_state import cmd_set_phase
    state = {"phase": "INIT", "batch": 0, "total_batches": 1, "batch_size": 25}
    pipeline_state._save_state(state)
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{SID}\n")
    with pytest.raises(SystemExit) as e:
        cmd_set_phase(["REPORT"])
    assert e.value.code == 1
    assert pipeline_state._load_state()["phase"] == "INIT"


def test_freshness_floor_scoped_to_cycle_phases(workdir, monkeypatch):
    """Single-visit phases (FETCH's inputs are preloaded before init by the
    eval harness) must not pass a floor; revisiting phases must (#85)."""
    import check_decompose_progress as cdp
    seen = []
    real_check = cdp.check_id

    def spy(phase, strat_id, since=None):
        seen.append((phase, since))
        return real_check(phase, strat_id, since=since)

    monkeypatch.setattr(cdp, "check_id", spy)

    _agent_phase_harness(workdir, "FETCH")
    pipeline_state.cmd_next_action([])
    # FETCH is complete, so the loop advances into DECOMPOSE; its pending
    # check must have been made WITHOUT a floor.
    decompose_calls = [s for p, s in seen if p == "decompose"]
    assert decompose_calls, "expected a DECOMPOSE pending check"
    assert all(s is None for s in decompose_calls)

    _agent_phase_harness(workdir, "RE_REVIEW")
    pipeline_state.cmd_next_action([])
    re_calls = [s for p, s in seen if p == "review_decomp"][0]
    assert re_calls is not None, "cycle phase must pass a freshness floor"


def test_relaunch_attempts_are_bounded(workdir, monkeypatch):
    """A strategy whose agent never completes stops the run loudly after
    MAX_LAUNCH_ATTEMPTS launches instead of burning the job's wall clock."""
    from pipeline_state import _load_state
    import check_decompose_progress as cdp
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    _agent_phase_harness(workdir, "RE_REVIEW")
    for _ in range(MAX_LAUNCH_ATTEMPTS):
        pipeline_state.cmd_next_action([])
    assert _load_state()["launch_attempts"][SID] == MAX_LAUNCH_ATTEMPTS
    with pytest.raises(SystemExit) as e:
        pipeline_state.cmd_next_action([])
    assert e.value.code == 1


def _touch(path, at):
    path.write_text(
        "---\nstrat_id: x\nscore: 3\n---\nbody\n")
    stamp = time.mktime(datetime.strptime(
        at, "%Y-%m-%dT%H:%M:%SZ").timetuple())
    os.utime(path, (stamp, stamp))


def test_set_allowlist(workdir):
    """`set` is an allowlist (#85): total_batches is the one
    dispatcher-computed setup value; every other key — the phase, the
    freshness anchor, the relaunch counters, arbitrary keys — is
    state-machine-owned and fails closed, including keys the state
    machine may add later."""
    from pipeline_state import cmd_set, _load_state
    _agent_phase_harness(workdir, "RE_REVIEW")
    before = _load_state()

    cmd_set(["total_batches=2"])
    after_set = _load_state()
    assert after_set["total_batches"] == 2
    assert after_set["phase"] == before["phase"]

    for key in ("phase", "phase_entry_for", "phase_entry_ts",
                "phase_entry_ns", "launch_attempts", "batch",
                "anything_else"):
        with pytest.raises(SystemExit) as e:
            cmd_set([key + "=1"])
        assert e.value.code == 1
    assert _load_state() == after_set


def test_partial_cap_launches_only_uncapped_ids(workdir, monkeypatch):
    """Capped ids are withheld from waves, not dropped: others still
    launch, and the run fails loudly only when nothing else remains
    (#85)."""
    import io
    import contextlib
    import check_decompose_progress as cdp
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    _agent_phase_harness(workdir, "RE_REVIEW")
    other = "RHAISTRAT-778"
    for path in ("tmp/pipeline-revise-ids.txt",
                 "tmp/pipeline-all-ids.txt"):
        with open(path, "w") as f:
            f.write(SID + "\n" + other + "\n")
    state = pipeline_state._load_state()
    state["launch_attempts"] = {SID: pipeline_state.MAX_LAUNCH_ATTEMPTS}
    pipeline_state._save_state(state)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pipeline_state.cmd_next_action([])
    out = yaml.safe_load(buf.getvalue())
    assert out["action"] == "launch_wave"
    assert len(out["agents"]) == 1
    assert other in out["agents"][0]["vars"]
    assert SID not in out["agents"][0]["vars"]
    state = pipeline_state._load_state()
    assert state["launch_attempts"][SID] == pipeline_state.MAX_LAUNCH_ATTEMPTS
    assert state["launch_attempts"][other] == 1


def test_freshness_floor_marks_old_artifact_pending(workdir):
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    _touch(path, "2026-12-10T00:00:00Z")
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since="2026-12-09T00:00:00Z"
    ) == "completed"
    # A file older than this cycle's phase entry counts as pending, even
    # though its content alone would satisfy the check.
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since="2026-12-11T00:00:00Z"
    ) == "pending"


def test_freshness_floor_ns_resolution(workdir):
    """Same-second artifacts written before the stamp stay pending (#85):
    the floor is nanoseconds, not whole seconds."""
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    path.write_text("---\nstrat_id: x\nscore: 3\n---\nbody\n")
    stamp_s = 1765401600.0  # 2026-12-11T00:00:00Z
    before_ns = int((stamp_s + 0.5) * 1e9)  # same second, after the write
    os.utime(path, ns=(int(stamp_s * 1e9), int(stamp_s * 1e9)))
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since=before_ns) == "pending"
    entry_after_write = int((stamp_s - 1) * 1e9)
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since=entry_after_write
    ) == "completed"


def test_freshness_floor_rejects_unparseable_anchor(workdir):
    """A malformed anchor fails closed: freshness cannot be shown."""
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    _touch(path, "2026-12-10T00:00:00Z")
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since="not-a-timestamp"
    ) == "pending"


def test_freshness_floor_stat_failure_is_pending(workdir, monkeypatch):
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    _touch(path, "2026-12-10T00:00:00Z")

    def boom(_path):
        raise OSError("stat failed")

    monkeypatch.setattr(os.path, "getmtime", boom)
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since="2026-12-09T00:00:00Z"
    ) == "pending"
