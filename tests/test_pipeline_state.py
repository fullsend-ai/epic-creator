#!/usr/bin/env python3
"""Tests for scripts/pipeline_state.py — first-revise skip on a clean review pass."""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pipeline_state
from artifact_utils import read_frontmatter
from pipeline_state import PHASE_CONFIG, advance


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for d in ("tmp", "artifacts/epic-reviews", "artifacts/epic-tasks"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def _write_md(path, data):
    path.write_text("---\n" + yaml.dump(data) + "---\nbody\n")


def _setup(workdir, reviews):
    """reviews: {strat_id: review frontmatter dict, or None for no review file}."""
    (workdir / "tmp/pipeline-active-ids.txt").write_text(
        "".join(f"{i}\n" for i in reviews))
    for strat_id, review in reviews.items():
        _write_md(workdir / f"artifacts/epic-tasks/{strat_id}-decomposition.md",
                  {"parent_strat": strat_id, "epic_count": 2,
                   "critical_path_length": 2, "revised": False})
        if review is not None:
            _write_md(workdir / f"artifacts/epic-reviews/{strat_id}-decomp-review.md",
                      {"strat_id": strat_id, **review})


def _revise_ids(workdir):
    return (workdir / "tmp/pipeline-revise-ids.txt").read_text().split()


def _revised_flag(workdir, strat_id):
    data, _ = read_frontmatter(
        str(workdir / f"artifacts/epic-tasks/{strat_id}-decomposition.md"))
    return data.get("revised", "absent")


CLEAN = {"score": 14, "pass": True, "recommendation": "accept", "issues": []}
MINOR = {"score": 13, "pass": True, "recommendation": "accept",
         "issues": [{"severity": "minor", "criterion": "DAG Coherence",
                     "description": "edge not justified"}]}
FAIL = {"score": 8, "pass": False, "recommendation": "revise",
        "issues": [{"severity": "major", "criterion": "HLR Coverage",
                    "description": "HLR-3 unmapped"}]}


class TestReviewDecompTransition:
    def test_all_clean_pass_skips_revise(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": CLEAN, "RHAISTRAT-2": CLEAN})
        nxt, summary = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "BATCH_DONE"
        assert "revise skipped" in summary
        # Sentinel left at the schema default; nothing was cleared.
        assert _revised_flag(workdir, "RHAISTRAT-1") is False
        assert not (workdir / "tmp/pipeline-revise-ids.txt").exists()

    def test_failing_review_revises(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": FAIL})
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"
        assert _revise_ids(workdir) == ["RHAISTRAT-1"]
        assert _revised_flag(workdir, "RHAISTRAT-1") == "absent"

    def test_pass_with_minor_issues_still_revises(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": MINOR})
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"
        assert _revise_ids(workdir) == ["RHAISTRAT-1"]

    def test_missing_review_revises(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": None})
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"
        assert _revise_ids(workdir) == ["RHAISTRAT-1"]

    def test_review_with_error_revises(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": {**CLEAN, "error": "agent crashed"}})
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"

    def test_review_missing_pass_field_revises(self, workdir):
        review = {k: v for k, v in CLEAN.items() if k != "pass"}
        _setup(workdir, {"RHAISTRAT-1": review})
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"

    @pytest.mark.parametrize("override", [
        {"score": 0},
        {"score": 9},
        {"score": None},
        {"recommendation": "revise"},
    ])
    def test_inconsistent_pass_revises(self, workdir, override):
        """pass: true that contradicts its own score or recommendation is not clean."""
        _setup(workdir, {"RHAISTRAT-1": {**CLEAN, **override}})
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"

    def test_unreadable_review_revises(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": None})
        (workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
         ).write_text("---\n: [unclosed\n---\n")
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"

    def test_mixed_batch_revises_only_non_clean(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": CLEAN, "RHAISTRAT-2": FAIL,
                         "RHAISTRAT-3": MINOR})
        nxt, summary = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"
        assert "2 to revise" in summary
        assert _revise_ids(workdir) == ["RHAISTRAT-2", "RHAISTRAT-3"]
        # The skipped ID keeps its sentinel so the poller reports it done...
        assert _revised_flag(workdir, "RHAISTRAT-1") is False
        # ...and only revised IDs are cleared to pending.
        assert _revised_flag(workdir, "RHAISTRAT-2") == "absent"
        assert _revised_flag(workdir, "RHAISTRAT-3") == "absent"

    def test_dry_run_writes_nothing(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": FAIL})
        nxt, _ = advance({"phase": "REVIEW_DECOMP"}, dry_run=True)
        assert nxt == "REVISE_DECOMP"
        assert not (workdir / "tmp/pipeline-revise-ids.txt").exists()
        assert _revised_flag(workdir, "RHAISTRAT-1") is False


class TestReviseWaveUsesReviseIds:
    def test_revise_decomp_dispatches_from_revise_ids(self):
        assert PHASE_CONFIG["REVISE_DECOMP"]["ids_file"] == "tmp/pipeline-revise-ids.txt"

    def test_re_review_check_first_cycle_reads_revise_ids(self, workdir):
        """Cycle 0 must check only the revised subset, not every active ID."""
        _setup(workdir, {"RHAISTRAT-1": CLEAN, "RHAISTRAT-2": FAIL})
        advance({"phase": "REVIEW_DECOMP"})
        # Simulate the revise agent for RHAISTRAT-2 making changes. RHAISTRAT-1
        # was skipped; force its flag true to prove it is not re-reviewed.
        for strat_id in ("RHAISTRAT-1", "RHAISTRAT-2"):
            _write_md(workdir / f"artifacts/epic-tasks/{strat_id}-decomposition.md",
                      {"parent_strat": strat_id, "epic_count": 2,
                       "critical_path_length": 2, "revised": True})
        nxt, _ = advance({"phase": "RE_REVIEW_CHECK", "revise_cycle": 0})
        assert nxt == "RE_REVIEW"
        assert _revise_ids(workdir) == ["RHAISTRAT-2"]
        assert (workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md").exists()
        assert not (workdir / "artifacts/epic-reviews/RHAISTRAT-2-decomp-review.md").exists()


# ---------- Late-writer containment (issue #85) ----------


EPIC_SCORED = {"epic_id": "E001", "type": "Implementation",
               "ai_signals": {"change_specificity": 1, "pattern_precedent": 1},
               "ai_implementability_score": 2, "ai_implementability": "Medium"}


@pytest.fixture
def pipeline(workdir):
    """A batch of two IDs, consumed at FETCH, with scored epics on disk."""
    (workdir / "artifacts/strat-tasks").mkdir(parents=True)
    ids = ["RHAISTRAT-1", "RHAISTRAT-2"]
    (workdir / "tmp/pipeline-active-ids.txt").write_text(
        "".join(f"{i}\n" for i in ids))
    for strat_id in ids:
        (workdir / f"artifacts/strat-tasks/{strat_id}.md").write_text("strategy\n")
        _write_md(workdir / f"artifacts/epic-tasks/{strat_id}-decomposition.md",
                  {"parent_strat": strat_id, "epic_count": 2})
        for n in (1, 2):
            _write_md(workdir / f"artifacts/epic-tasks/{strat_id}-E00{n}.md",
                      EPIC_SCORED)
        _write_md(workdir / f"artifacts/epic-reviews/{strat_id}-decomp-review.md",
                  {"strat_id": strat_id, **CLEAN})
    yield workdir
    pipeline_state._set_sealed(False)  # let pytest clean up tmp_path


def _consume_and_report(state=None):
    """Consume the FETCH wave, then take REPORT -> DONE."""
    state = state or {"phase": "FETCH"}
    nxt, _ = advance(state)
    assert nxt == "DECOMPOSE"
    return advance({"phase": "REPORT"})


def _report_blocked(capsys):
    with pytest.raises(SystemExit) as exc:
        advance({"phase": "REPORT"})
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "late writer detected" in err
    return err


def _writable(path):
    return bool(os.stat(path).st_mode & 0o222)


class TestManifestAtConsumption:
    def test_consuming_an_agent_phase_records_hashes(self, pipeline):
        advance({"phase": "FETCH"})
        manifest = yaml.safe_load(
            (pipeline / pipeline_state.STATE_MANIFEST_FILE).read_text())
        assert sorted(manifest) == ["RHAISTRAT-1", "RHAISTRAT-2"]
        assert sorted(manifest["RHAISTRAT-1"]) == [
            "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md",
            "artifacts/epic-tasks/RHAISTRAT-1-E001.md",
            "artifacts/epic-tasks/RHAISTRAT-1-E002.md",
            "artifacts/epic-tasks/RHAISTRAT-1-decomposition.md",
            "artifacts/strat-tasks/RHAISTRAT-1.md",
        ]

    def test_noop_and_dry_run_transitions_record_nothing(self, pipeline):
        advance({"phase": "FETCH"}, dry_run=True)
        advance({"phase": "RE_REVIEW_CHECK"})
        assert not (pipeline / pipeline_state.STATE_MANIFEST_FILE).exists()

    def test_transition_writes_are_part_of_the_validated_state(self, pipeline):
        """REVIEW_DECOMP clears the revised flag itself; that is not a late write."""
        _write_md(pipeline / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md",
                  {"strat_id": "RHAISTRAT-1", **FAIL})
        advance({"phase": "FETCH"})
        assert advance({"phase": "REVIEW_DECOMP"})[0] == "REVISE_DECOMP"
        assert advance({"phase": "REPORT"})[0] == "DONE"


class TestVerifyBeforeDone:
    def test_unchanged_artifacts_reach_done_and_are_sealed(self, pipeline):
        nxt, _ = _consume_and_report()
        assert nxt == "DONE"
        for domain in ("artifacts/strat-tasks", "artifacts/epic-tasks",
                       "artifacts/epic-reviews"):
            assert not _writable(pipeline / domain)
        assert not _writable(pipeline / "artifacts/epic-tasks/RHAISTRAT-1-E001.md")

    def test_late_delete_and_body_only_rewrite_block_done(self, pipeline, capsys):
        advance({"phase": "FETCH"})
        # The case-002 zombie: delete an epic, rewrite another body-only.
        os.remove(pipeline / "artifacts/epic-tasks/RHAISTRAT-1-E002.md")
        (pipeline / "artifacts/epic-tasks/RHAISTRAT-1-E001.md").write_text("body\n")
        err = _report_blocked(capsys)
        assert "RHAISTRAT-1-E002.md was deleted" in err
        assert "RHAISTRAT-1-E001.md was modified" in err
        # Fail-visible: nothing is restored and nothing is sealed.
        assert not (pipeline / "artifacts/epic-tasks/RHAISTRAT-1-E002.md").exists()
        assert _writable(pipeline / "artifacts/epic-tasks")

    def test_late_created_file_blocks_done(self, pipeline, capsys):
        advance({"phase": "FETCH"})
        _write_md(pipeline / "artifacts/epic-tasks/RHAISTRAT-2-E003.md", EPIC_SCORED)
        assert "RHAISTRAT-2-E003.md was created" in _report_blocked(capsys)

    def test_repo_resolution_is_a_validated_domain(self, pipeline, capsys):
        resolution = pipeline / "artifacts/repo-resolution"
        resolution.mkdir()
        (resolution / "RHAISTRAT-1-result.json").write_text("{}")
        advance({"phase": "FETCH"})
        (resolution / "RHAISTRAT-1-result.json").write_text('{"late": true}')
        assert "RHAISTRAT-1-result.json was modified" in _report_blocked(capsys)

    @pytest.mark.parametrize("name,fields", [
        ("RHAISTRAT-1-E001.md", {"ai_implementability_score": None}),
        ("RHAISTRAT-1-E001.md", {"ai_implementability": None}),
        ("RHAISTRAT-1-BRANCH-A-E001.md", {"ai_implementability_score": None,
                                          "ai_implementability": None}),
        ("RHAISTRAT-1-E001.md", {"type": "Investigation",
                                 "investigation_signals": {},
                                 "ai_implementability_score": None}),
    ])
    def test_null_score_with_signals_blocks_done(self, pipeline, capsys,
                                                 name, fields):
        _write_md(pipeline / f"artifacts/epic-tasks/{name}",
                  {**EPIC_SCORED, **fields})
        advance({"phase": "FETCH"})
        err = _report_blocked(capsys)
        assert f"{name} has a signal block but a null" in err

    def test_null_score_without_signals_is_not_flagged(self, pipeline):
        _write_md(pipeline / "artifacts/epic-tasks/RHAISTRAT-1-E001.md",
                  {"epic_id": "E001", "type": "Implementation", "ai_signals": {},
                   "ai_implementability_score": None})
        assert _consume_and_report()[0] == "DONE"

    def test_change_during_verification_blocks_done(self, pipeline, capsys,
                                                    monkeypatch):
        advance({"phase": "FETCH"})
        real = pipeline_state._null_score_epics

        def writer_during_check(ids):
            (pipeline / "artifacts/epic-tasks/RHAISTRAT-2-E001.md").write_text("x")
            return real(ids)

        monkeypatch.setattr(pipeline_state, "_null_score_epics",
                            writer_during_check)
        err = _report_blocked(capsys)
        assert "RHAISTRAT-2-E001.md was modified during verification" in err

    def test_change_between_verification_and_seal_blocks_done(
            self, pipeline, capsys, monkeypatch):
        advance({"phase": "FETCH"})
        real = pipeline_state._set_sealed

        def writer_before_seal(sealed):
            if sealed:
                (pipeline / "artifacts/epic-tasks/RHAISTRAT-2-E001.md"
                 ).write_text("x")
            return real(sealed)

        monkeypatch.setattr(pipeline_state, "_set_sealed", writer_before_seal)
        err = _report_blocked(capsys)
        assert "RHAISTRAT-2-E001.md was modified while sealing" in err

    def test_missing_manifest_blocks_done(self, pipeline, capsys):
        assert "no validated-state manifest" in _report_blocked(capsys)

    def test_symlinked_domain_is_not_sealed(self, pipeline, tmp_path_factory):
        outside = tmp_path_factory.mktemp("outside")
        (outside / "RHAISTRAT-1-result.json").write_text("{}")
        os.symlink(outside, pipeline / "artifacts/repo-resolution")
        assert _consume_and_report()[0] == "DONE"
        assert _writable(outside)
        assert _writable(outside / "RHAISTRAT-1-result.json")


class TestUnseal:
    def test_batch_start_unseals(self, pipeline):
        _consume_and_report()
        (pipeline / "tmp/pipeline-batch-1-ids.txt").write_text("RHAISTRAT-1\n")
        assert advance({"phase": "BATCH_START"})[0] == "FETCH"
        assert _writable(pipeline / "artifacts/epic-tasks")
        assert _writable(pipeline / "artifacts/epic-tasks/RHAISTRAT-1-E001.md")

    def test_init_unseals_and_resets_manifest(self, pipeline, monkeypatch):
        monkeypatch.delenv("EPIC_CREATOR_REPOSITORY_MODE", raising=False)
        _consume_and_report()
        pipeline_state.cmd_init([])
        assert _writable(pipeline / "artifacts/epic-reviews")
        assert _writable(pipeline / "artifacts/strat-tasks/RHAISTRAT-1.md")
        assert not (pipeline / pipeline_state.STATE_MANIFEST_FILE).exists()


class TestPhaseSkipBlocked:
    @pytest.fixture
    def state_file(self, workdir):
        pipeline_state._save_state({"phase": "REPORT", "batch": 1})
        return workdir / pipeline_state.STATE_FILE

    @pytest.mark.parametrize("args", [["DONE"], ["REPORT"], ["FETCH"], [],
                                      ["BATCH_START", "DONE"]])
    def test_set_phase_rejects_anything_but_batch_start(self, state_file, args):
        with pytest.raises(SystemExit) as exc:
            pipeline_state.cmd_set_phase(args)
        assert exc.value.code == 1
        assert yaml.safe_load(state_file.read_text())["phase"] == "REPORT"

    def test_set_phase_batch_start_works(self, state_file):
        pipeline_state.cmd_set_phase(["BATCH_START"])
        assert yaml.safe_load(state_file.read_text())["phase"] == "BATCH_START"

    def test_set_refuses_phase_key(self, state_file, capsys):
        with pytest.raises(SystemExit) as exc:
            pipeline_state.cmd_set(["total_batches=3", "phase=DONE"])
        assert exc.value.code == 1
        assert "phase key is not settable" in capsys.readouterr().err
        state = yaml.safe_load(state_file.read_text())
        assert state["phase"] == "REPORT"
        assert "total_batches" not in state  # nothing applied

    def test_set_other_keys_still_works(self, state_file):
        pipeline_state.cmd_set(["total_batches=3"])
        assert yaml.safe_load(state_file.read_text())["total_batches"] == 3
