#!/usr/bin/env python3
"""Tests for the #85 blocking-dispatch additions to pipeline_state.

Covers the runtime-concurrency cap in wave sizing, the phase-entry stamp that
anchors the freshness floor, and the freshness floor itself: an artifact
written before the current phase's entry never satisfies that phase, so
revise/re-review cycles cannot advance on a previous cycle's file (the class
the production lifetime audit documented; rfe-creator's AISDSC-33 lesson).
"""
import os
import sys
import time
from datetime import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pipeline_state
from pipeline_state import DEFAULT_SUBAGENT_CAP, _stamp_phase_entry, _subagent_cap


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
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


def test_wave_size_respects_the_lower_of_batch_and_cap(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "3")
    config = {"parallel": []}
    assert _wave_size({"batch_size": 25}, config) == 3
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "20")
    assert _wave_size({"batch_size": 4}, config) == 4
    config = {"parallel": ["review"]}
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "3")
    # decompose+review per strategy: a cap of 3 admits 1 full strategy.
    assert _wave_size({"batch_size": 25}, config) == 1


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
    state = {"phase": "RE_REVIEW"}
    first = _stamp_phase_entry(state)
    assert state["phase_entry_ts"] == first
    again = _stamp_phase_entry({"phase": "RE_REVIEW",
                                "phase_entry_for": "RE_REVIEW",
                                "phase_entry_ts": first})
    assert again == first
    assert (workdir / "tmp/pipeline-phase-entry.txt").read_text() == first
    state["phase"] = "RE_REVISE"
    later = _stamp_phase_entry(state)
    assert later > first
    assert state["phase_entry_for"] == "RE_REVISE"
    assert (workdir / "tmp/pipeline-phase-entry.txt").read_text() == later


def _touch(path, at):
    path.write_text(
        "---\nstrat_id: x\nscore: 3\n---\nbody\n")
    stamp = time.mktime(datetime.strptime(
        at, "%Y-%m-%dT%H:%M:%SZ").timetuple())
    os.utime(path, (stamp, stamp))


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


def test_freshness_floor_ignores_unparseable_anchor(workdir):
    from check_decompose_progress import check_id
    path = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
    _touch(path, "2026-12-10T00:00:00Z")
    assert check_id(
        "review_decomp", "RHAISTRAT-1", since="not-a-timestamp"
    ) == "completed"
