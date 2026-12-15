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
    """A strategy whose agent never completes is recorded as an error row
    after MAX_LAUNCH_ATTEMPTS launches; the run continues to the retry
    machinery instead of dying and stranding every completed strategy
    (#85)."""
    from pipeline_state import _load_state
    import check_decompose_progress as cdp
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    _agent_phase_harness(workdir, "RE_REVIEW")
    for _ in range(MAX_LAUNCH_ATTEMPTS):
        pipeline_state.cmd_next_action([])
    assert _load_state()["launch_attempts"][SID] == MAX_LAUNCH_ATTEMPTS
    pipeline_state.cmd_next_action([])
    # Removed from the phase's id file: no later phase polls or launches it.
    assert SID not in open("tmp/pipeline-revise-ids.txt").read().split()
    # The cap is recorded as the review file's error row — the same shape
    # the review agent writes for "decomposition summary missing" — so the
    # poller, BATCH_DONE's error scan, error_collect's retry routing and
    # build_row all read it without any signature changes (#85).
    from artifact_utils import read_frontmatter
    data, _ = read_frontmatter(
        f"artifacts/epic-reviews/{SID}-decomp-review.md")
    assert data["error"] == (
        f"launch cap: RE_REVIEW, {MAX_LAUNCH_ATTEMPTS} attempts"
        " without completing")
    assert data["score"] == 0 and data["pass"] is False
    # The run reached BATCH_DONE's error scan and was routed to the
    # ERROR_COLLECT retry rather than exiting.
    assert _load_state()["phase"] == "ERROR_COLLECT"


def test_re_review_check_deletes_old_review_before_dispatch(workdir):
    """#85 council pin: a re-review wave must never be satisfied by a
    previous cycle's review. RE_REVIEW_CHECK deletes the old review file
    before the wave is offered, so reused completion fields (score/pass)
    cannot complete the phase and a body edit cannot refresh a stale
    verdict into a fresh one."""
    state = {"phase": "RE_REVIEW_CHECK", "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0,
             "no_edit_re_reviewed": []}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open("tmp/pipeline-revise-ids.txt", "w") as f:
        f.write(f"{SID}\n")
    with open("artifacts/epic-tasks/"
              f"{SID}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": SID,
                                      "revised": True}) + "---\nbody\n")
    review = f"artifacts/epic-reviews/{SID}-decomp-review.md"
    with open(review, "w") as f:
        f.write("---\n" + yaml.dump({"strat_id": SID, "score": 3,
                                      "pass": True}) + "---\nbody\n")

    pipeline_state.cmd_advance([])
    assert pipeline_state._load_state()["phase"] == "RE_REVIEW"
    assert not os.path.exists(review), \
        "RE_REVIEW_CHECK must delete the old review before dispatch"


def test_revise_transition_resets_revised_flag(workdir):
    """#85 council pin: the revise wave is invalidated pre-dispatch by
    removing ``revised`` from the decomposition frontmatter, so a previous
    cycle's flag cannot complete the revise poll."""
    state = {"phase": "REVIEW_DECOMP", "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open("tmp/pipeline-active-ids.txt", "w") as f:
        f.write(f"{SID}\n")
    with open("artifacts/epic-tasks/"
              f"{SID}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": SID,
                                      "revised": False}) + "---\nbody\n")
    with open(f"artifacts/epic-reviews/{SID}-decomp-review.md", "w") as f:
        f.write("---\n" + yaml.dump({"strat_id": SID, "score": 3,
                                      **{"pass": False}}) + "---\nbody\n")

    pipeline_state.cmd_advance([])
    assert pipeline_state._load_state()["phase"] == "REVISE_DECOMP"
    from artifact_utils import read_frontmatter
    data, _ = read_frontmatter(
        f"artifacts/epic-tasks/{SID}-decomposition.md")
    assert "revised" not in (data or {}), \
        "the revise wave must start with the completion flag cleared"


def test_error_collect_trusts_saved_retry_list_after_crash(workdir):
    """The crash-after-deletion case (#85): a collection run wrote the
    retry list, then crashed after removing one id's review file. The
    rerun must trust the saved list — never rescan, which would drop the
    already-cleaned id from the retry batch."""
    import error_collect
    ids = ["RHAISTRAT-778", "RHAISTRAT-779"]
    for sid in ids:
        with open(f"artifacts/epic-tasks/{sid}-decomposition.md", "w") as f:
            f.write("---\n" + yaml.dump({"parent_strat": sid,
                                          "epic_count": 1,
                                          "decompose_complete": True})
                    + "---\nbody\n")
    # Crash point: only 779's review survives; the saved retry list names both.
    with open("artifacts/epic-reviews/RHAISTRAT-779-decomp-review.md",
              "w") as f:
        f.write("---\n" + yaml.dump({"strat_id": "RHAISTRAT-779",
                                      "score": 0,
                                      "pass": False,
                                      "error": "launch cap: RE_REVIEW"})
                + "---\nbody\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write("\n".join(ids) + "\n")
    with open("tmp/pipeline-retry-ids.txt", "w") as f:
        f.write("\n".join(ids) + "\n")
    with open("tmp/pipeline-state.yaml", "w") as f:
        f.write(yaml.dump({"phase": "BATCH_DONE", "batch": 1,
                           "total_batches": 1, "headless": True,
                           "announce_complete": False, "batch_size": 25,
                           "start_time": "2026-12-02T15:00:00Z",
                           "retry_cycle": 0}))

    error_collect.main()

    with open("tmp/pipeline-batch-1-ids.txt") as f:
        assert f.read().split() == ids
    state = yaml.safe_load(open("tmp/pipeline-state.yaml"))
    assert state["retry_cycle"] == 1
    assert state["batch"] == 0
    assert state["total_batches"] == 1
    # 779's stale review is removed with the retry; 778's was already gone.
    assert not os.path.exists(
        "artifacts/epic-reviews/RHAISTRAT-779-decomp-review.md")


def test_error_collect_routes_capped_ids_and_clears_stub(workdir,
                                                           monkeypatch):
    """The cap's error review routes the id into the ERROR_COLLECT retry
    and is deleted with it, so the retry's review wave can run fresh
    (check_id treats an error review as terminal, never pending) (#85)."""
    import check_decompose_progress as cdp
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    _agent_phase_harness(workdir, "RE_REVIEW")
    with open(f"artifacts/epic-tasks/{SID}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": SID,
                                      "epic_count": 1}) + "---\nbody\n")
    for _ in range(MAX_LAUNCH_ATTEMPTS + 1):
        pipeline_state.cmd_next_action([])
    review = f"artifacts/epic-reviews/{SID}-decomp-review.md"
    assert os.path.exists(review)

    import error_collect
    error_collect.main()
    with open("tmp/pipeline-retry-ids.txt") as f:
        assert f.read().split() == [SID]
    assert not os.path.exists(review), \
        "the stale error review must be deleted with the retry"


def test_capped_error_review_is_replaced_by_real_verdict(workdir,
                                                         monkeypatch):
    """A completed retry review replaces the cap's error row: the stub is
    a record, not a verdict (#85)."""
    import check_decompose_progress as cdp
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    _agent_phase_harness(workdir, "RE_REVIEW")
    with open(f"artifacts/epic-tasks/{SID}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": SID,
                                      "epic_count": 1}) + "---\nbody\n")
    for _ in range(MAX_LAUNCH_ATTEMPTS + 1):
        pipeline_state.cmd_next_action([])

    import generate_run_report as grr
    row = grr.build_row(SID)
    assert row["status"] == "error"
    assert "launch cap" in row["error"]

    from artifact_utils import write_frontmatter
    write_frontmatter(f"artifacts/epic-reviews/{SID}-decomp-review.md", {
        "strat_id": SID, "score": 13, **{"pass": True},
        "recommendation": "accept"}, "decomp-review")
    row = grr.build_row(SID)
    assert row["status"] == "passed"
    assert row["score"] == 13


def test_cycle_phase_missing_anchor_fails_closed(workdir):
    """A cycle phase whose state lacks the nanosecond freshness anchor is
    corrupt or predates the protocol: next-action must fail closed with a
    restart instruction, never silently disable the floor (#85)."""
    _agent_phase_harness(workdir, "RE_REVIEW")
    state = pipeline_state._load_state()
    for key in ("phase_entry_ns", "phase_entry_for"):
        state.pop(key, None)
    pipeline_state._save_state(state)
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
    """Capped ids are withheld from waves and recorded as error rows:
    others still launch, and the run never advances past the capped id's
    incomplete artifact (#85)."""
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
    # The capped id is removed from the phase's id file, so no later
    # wave or phase can poll or launch it (#85).
    with open("tmp/pipeline-revise-ids.txt") as f:
        remaining_ids = f.read().split()
    assert SID not in remaining_ids
    assert other in remaining_ids
    from artifact_utils import read_frontmatter
    data, _ = read_frontmatter(
        f"artifacts/epic-reviews/{SID}-decomp-review.md")
    assert "launch cap" in data["error"]
    # Only capped ids get the error review.
    assert not os.path.exists(
        f"artifacts/epic-reviews/{other}-decomp-review.md")


def _ns(at):
    """Nanosecond anchor for a UTC timestamp string, matching _touch."""
    return int(time.mktime(datetime.strptime(
        at, "%Y-%m-%dT%H:%M:%SZ").timetuple()) * 1e9)


def test_freshness_floor_marks_old_artifact_pending(workdir):
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    _touch(path, "2026-12-10T00:00:00Z")
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since=_ns("2026-12-09T00:00:00Z")
    ) == "completed"
    # A file older than this cycle's phase entry counts as pending, even
    # though its content alone would satisfy the check.
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since=_ns("2026-12-11T00:00:00Z")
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
    """A non-integer anchor fails closed: freshness cannot be shown."""
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    _touch(path, "2026-12-10T00:00:00Z")
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since="not-a-timestamp"
    ) == "pending"
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since=None) == "completed"


def test_freshness_floor_stat_failure_is_pending(workdir, monkeypatch):
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    _touch(path, "2026-12-10T00:00:00Z")

    def boom(_path, **_kw):
        raise OSError("stat failed")

    monkeypatch.setattr(os, "stat", boom)
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since=_ns("2026-12-09T00:00:00Z")
    ) == "pending"


def test_cap_quarantines_unreadable_summary_keeps_healthy_batch(workdir,
                                                                monkeypatch):
    """A decapped strategy whose summary is a body-only draft is quarantined
    at cap time, so both report builders emit the error-without-summary row
    and the healthy strategies in the same batch still reach the report
    (#85 qodo high / fullsend edge-case)."""
    import check_decompose_progress as cdp

    healthy, capped = "RHAISTRAT-801", "RHAISTRAT-802"
    monkeypatch.setattr(
        cdp, "check_id",
        lambda *a, **k: "pending" if a[1] == capped else "completed")

    state = {"phase": "RE_REVIEW", "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open("tmp/pipeline-revise-ids.txt", "w") as f:
        f.write(f"{healthy}\n{capped}\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{healthy}\n{capped}\n")

    # Healthy strategy: valid epic-task summary.
    with open(f"artifacts/epic-tasks/{healthy}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": healthy,
                                      "epic_count": 1,
                                      "revised": False}) + "---\nbody\n")
    # Capped strategy: body-only summary — no frontmatter at all.
    with open(f"artifacts/epic-tasks/{capped}-decomposition.md", "w") as f:
        f.write("# Decomposition\n\nAgent died before setting frontmatter.\n")
    for sid in (healthy, capped):
        with open(f"artifacts/epic-reviews/{sid}-decomp-review.md", "w") as f:
            f.write("---\n" + yaml.dump({"strat_id": sid, "score": 14,
                                          "pass": True}) + "---\nbody\n")

    for _ in range(MAX_LAUNCH_ATTEMPTS + 1):
        pipeline_state.cmd_next_action([])

    # The capped summary is quarantined, not silently consumed.
    assert not os.path.exists(
        f"artifacts/epic-tasks/{capped}-decomposition.md")
    with open(f"artifacts/epic-tasks/{capped}-decomposition.md.invalid") as f:
        assert "Agent died before setting frontmatter." in f.read()
    # The healthy summary is untouched.
    assert os.path.isfile(f"artifacts/epic-tasks/{healthy}-decomposition.md")
    # Both rows are buildable; capped one is the error row.
    from generate_run_report import build_results
    rows = {r["strat_id"]: r for r in build_results([healthy, capped])}
    assert rows[capped]["status"] == "error"
    assert rows[healthy]["status"] == "decomposed"


def test_cap_leaves_unbuildable_summary_when_report_not_involved(workdir,
                                                                 monkeypatch):
    """A capped strategy whose summary parses fine is NOT quarantined (#85)."""
    import check_decompose_progress as cdp

    sid = "RHAISTRAT-803"
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    state = {"phase": "REVISE_DECOMP", "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open("tmp/pipeline-revise-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open(f"artifacts/epic-tasks/{sid}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": sid,
                                      "epic_count": 2,
                                      "decompose_complete": True})
                + "---\nbody\n")

    for _ in range(MAX_LAUNCH_ATTEMPTS + 1):
        pipeline_state.cmd_next_action([])

    assert os.path.isfile(f"artifacts/epic-tasks/{sid}-decomposition.md")
    assert not os.path.exists(
        f"artifacts/epic-tasks/{sid}-decomposition.md.invalid")


def test_revise_cap_invalidates_decompose_complete(workdir, monkeypatch):
    """A revision capped at the launch limit must not sail through retry on
    the half-edited decomposition: the completion sentinel is cleared so the
    retry re-decomposes from scratch (#85)."""
    import check_decompose_progress as cdp

    sid = "RHAISTRAT-804"
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    state = {"phase": "REVISE_DECOMP", "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open("tmp/pipeline-revise-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open(f"artifacts/epic-tasks/{sid}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": sid,
                                      "epic_count": 2,
                                      "decompose_complete": True,
                                      "revised": True})
                + "---\nbody\n")

    for _ in range(MAX_LAUNCH_ATTEMPTS + 1):
        pipeline_state.cmd_next_action([])

    from artifact_utils import read_frontmatter
    data, _ = read_frontmatter(
        f"artifacts/epic-tasks/{sid}-decomposition.md")
    assert data["decompose_complete"] is False


def test_resume_after_cap_crash_does_not_redispatch_stubbed(workdir,
                                                             monkeypatch):
    """Crash window between the cap stub and the id-list rewrite (#85):
    a resumed run must finish the interrupted removal, not route the
    cap-stubbed strategy into revision again."""
    import check_decompose_progress as cdp

    sid = "RHAISTRAT-805"
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    state = {"phase": "RE_REVIEW", "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open("tmp/pipeline-revise-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open(f"artifacts/epic-reviews/{sid}-decomp-review.md", "w") as f:
        f.write("---\n" + yaml.dump({"strat_id": sid, "score": 0,
                                      "pass": False,
                                      "error": "launch cap: RE_REVIEW,"
                                               " 3 attempts without"
                                               " completing"})
                + "---\nbody\n")

    pipeline_state.cmd_next_action([])

    assert sid not in open("tmp/pipeline-revise-ids.txt").read().split()
    assert pipeline_state._load_state()["phase"] != "RE_REVIEW"


def test_error_collect_stops_loudly_when_stale_review_cannot_be_removed(
        workdir, monkeypatch):
    """A stale review that cannot be deleted would silently spend the one
    retry cycle on an id that can never re-review — stop loudly instead
    (#85)."""
    import error_collect

    sid = "RHAISTRAT-806"
    with open(f"artifacts/epic-tasks/{sid}-decomposition.md", "w") as f:
        f.write("---\n" + yaml.dump({"parent_strat": sid,
                                      "epic_count": 1,
                                      "decompose_complete": True})
                + "---\nbody\n")
    with open(f"artifacts/epic-reviews/{sid}-decomp-review.md", "w") as f:
        f.write("---\n" + yaml.dump({"strat_id": sid, "score": 0,
                                      "pass": False,
                                      "error": "launch cap: DECOMPOSE"})
                + "---\nbody\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{sid}\n")

    real_remove = os.remove

    def flaky(path, *args, **kwargs):
        raise PermissionError("operation not permitted")

    monkeypatch.setattr(os, "remove", flaky)
    with pytest.raises(SystemExit) as e:
        error_collect.main()
    assert e.value.code == 1


def test_resume_requarantines_summary_from_crashed_cap(workdir,
                                                       monkeypatch):
    """A cap stub already on disk with a body-only summary (crash after stub
    before quarantine) is finished on resume: summary renamed aside, ID
    removed from the phase (#85)."""
    import check_decompose_progress as cdp

    sid = "RHAISTRAT-807"
    monkeypatch.setattr(cdp, "check_id", lambda *a, **k: "pending")
    state = {"phase": "REVISE_DECOMP", "batch": 1, "total_batches": 1,
             "batch_size": 25, "retry_cycle": 0}
    _stamp_phase_entry(state)
    pipeline_state._save_state(state)
    with open("tmp/pipeline-revise-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open("tmp/pipeline-all-ids.txt", "w") as f:
        f.write(f"{sid}\n")
    with open(f"artifacts/epic-tasks/{sid}-decomposition.md", "w") as f:
        f.write("# Decomposition\n\nAgent died before setting frontmatter.\n")
    with open(f"artifacts/epic-reviews/{sid}-decomp-review.md", "w") as f:
        f.write("---\n" + yaml.dump({"strat_id": sid, "score": 0,
                                      "pass": False,
                                      "error": "launch cap: REVISE_DECOMP,"
                                               " 3 attempts without"
                                               " completing"})
                + "---\nbody\n")

    pipeline_state.cmd_next_action([])

    assert not os.path.exists(f"artifacts/epic-tasks/{sid}-decomposition.md")
    assert os.path.isfile(f"artifacts/epic-tasks/{sid}-decomposition.md.invalid")
    assert sid not in open("tmp/pipeline-revise-ids.txt").read().split()
