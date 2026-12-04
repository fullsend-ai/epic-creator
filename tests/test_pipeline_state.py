#!/usr/bin/env python3
"""Tests for scripts/pipeline_state.py — first-revise skip on a clean review pass."""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from artifact_utils import read_frontmatter
from pipeline_state import PHASE_CONFIG, advance


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for d in ("tmp", "artifacts/epic-reviews", "artifacts/epic-tasks"):
        (tmp_path / d).mkdir(parents=True)
    yield tmp_path
    # verify-final seals the artifact directories read-only; undo it so
    # pytest can clean up the temp directory.
    from pipeline_state import _unseal_artifacts
    _unseal_artifacts()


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


# ---------- Dispatcher-owned completion: quiesce, verify, then exit ----------

SCORED = {"type": "Implementation", "ai_signals": {"change_specificity": 1},
          "ai_implementability_score": 1, "ai_implementability": "Medium"}
UNSCORED = {**SCORED, "ai_implementability_score": None,
            "ai_implementability": None}


def _epic(workdir, name):
    return workdir / "artifacts/epic-tasks" / name


def _write_epics(workdir, strat_id, n, fm=SCORED):
    for i in range(1, n + 1):
        _write_md(_epic(workdir, f"{strat_id}-E{i:03d}.md"),
                  {"epic_id": f"{strat_id}-E{i:03d}", **fm})


def _decomposed(workdir, strat_id="RHAISTRAT-1", n=3, fm=SCORED):
    """Decompose output on disk, IDs registered, DECOMPOSE wave consumed."""
    (workdir / "tmp/pipeline-active-ids.txt").write_text(f"{strat_id}\n")
    (workdir / "tmp/pipeline-all-ids.txt").write_text(f"{strat_id}\n")
    _write_md(workdir / f"artifacts/epic-tasks/{strat_id}-decomposition.md",
              {"parent_strat": strat_id, "epic_count": n,
               "decompose_complete": True})
    _write_epics(workdir, strat_id, n, fm)
    advance({"phase": "DECOMPOSE"})


def _verify():
    from pipeline_state import cmd_verify_final
    cmd_verify_final([])


def _write_state(workdir, phase):
    (workdir / "tmp/pipeline-state.yaml").write_text(
        yaml.dump({"phase": phase, "batch": 1, "total_batches": 1,
                   "batch_size": 25, "retry_cycle": 0, "headless": True}))


def _next_action(capsys):
    from pipeline_state import cmd_next_action
    capsys.readouterr()
    cmd_next_action([])
    return yaml.safe_load(capsys.readouterr().out)


@pytest.fixture
def no_scoring(monkeypatch):
    """Stub the scoring subprocess (scripts/ is not under the tmp workdir)."""
    import pipeline_state
    monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda _: None)


class TestCompletionPhases:
    def test_last_batch_goes_to_quiesce_not_report(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": CLEAN})
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-1\n")
        nxt, _ = advance({"phase": "BATCH_DONE", "batch": 1,
                          "total_batches": 1, "retry_cycle": 1})
        assert nxt == "QUIESCE"

    def test_quiesce_then_verify_then_report(self, workdir):
        assert advance({"phase": "QUIESCE"})[0] == "VERIFY"
        assert advance({"phase": "VERIFY"})[0] == "REPORT"

    def test_next_action_blocks_on_quiesce_until_acknowledged(
            self, workdir, capsys):
        from pipeline_state import cmd_quiesced
        _write_state(workdir, "QUIESCE")
        out = _next_action(capsys)
        assert out["action"] == "quiesce"
        assert "TaskStop" in out["message"]
        # Asking again without the acknowledgement does not advance.
        assert _next_action(capsys)["action"] == "quiesce"
        cmd_quiesced([])
        out = _next_action(capsys)
        assert out == {"action": "run_script", "phase": "VERIFY",
                       "message": "VERIFY: run-phase"}

    def test_quiesced_outside_quiesce_phase_fails(self, workdir):
        from pipeline_state import cmd_quiesced
        _write_state(workdir, "VERIFY")
        with pytest.raises(SystemExit) as exc:
            cmd_quiesced([])
        assert exc.value.code == 1

    def test_advance_requires_quiesce_acknowledgement(self, workdir):
        from pipeline_state import cmd_advance
        _write_state(workdir, "QUIESCE")
        with pytest.raises(SystemExit):
            cmd_advance([])


class TestFreezeAndVerify:
    def test_freeze_runs_after_pipeline_scoring(self, workdir, monkeypatch):
        import pipeline_state

        def score(_ids_file):
            _write_epics(workdir, "RHAISTRAT-1", 1)
        monkeypatch.setattr(pipeline_state, "_compute_ai_scores", score)
        _decomposed(workdir, n=1, fm=UNSCORED)
        frozen = workdir / "tmp/validated/RHAISTRAT-1/epic-tasks"
        data, _ = read_frontmatter(str(frozen / "RHAISTRAT-1-E001.md"))
        assert data["ai_implementability_score"] == 1

    def test_late_writer_after_consumption_is_reverted(
            self, workdir, no_scoring):
        """The case-002 signature: deletes, body-only rewrite, null rebuild."""
        _decomposed(workdir, n=3)
        validated = {p.name: p.read_bytes()
                     for p in (workdir / "artifacts/epic-tasks").iterdir()}
        _epic(workdir, "RHAISTRAT-1-E003.md").unlink()
        _epic(workdir, "RHAISTRAT-1-E001.md").write_text("body only\n")
        _write_md(_epic(workdir, "RHAISTRAT-1-E002.md"),
                  {"epic_id": "RHAISTRAT-1-E002", **UNSCORED})
        _write_md(_epic(workdir, "RHAISTRAT-1-E004.md"),
                  {"epic_id": "RHAISTRAT-1-E004", **UNSCORED})
        _verify()
        published = {p.name: p.read_bytes()
                     for p in (workdir / "artifacts/epic-tasks").iterdir()}
        assert published == validated

    def test_late_symlink_is_replaced_not_followed(self, workdir, no_scoring):
        _decomposed(workdir, n=1)
        outside = workdir / "outside.md"
        outside.write_text("untouched\n")
        epic = _epic(workdir, "RHAISTRAT-1-E001.md")
        epic.unlink()
        epic.symlink_to(outside)
        _verify()
        assert not epic.is_symlink()
        assert read_frontmatter(str(epic))[0]["ai_implementability_score"] == 1
        assert outside.read_text() == "untouched\n"

    def test_freeze_does_not_follow_symlinked_snapshot_ancestor(
            self, workdir, no_scoring, capsys):
        outside = workdir / "outside-snap"
        (outside / "epic-tasks").mkdir(parents=True)
        (outside / "epic-tasks" / "keep.md").write_text("keep\n")
        (workdir / "tmp/validated").mkdir(parents=True, exist_ok=True)
        (workdir / "tmp/validated/RHAISTRAT-1").symlink_to(outside)
        _decomposed(workdir, n=1)
        assert "not freezing" in capsys.readouterr().err
        assert [p.name for p in (outside / "epic-tasks").iterdir()] \
            == ["keep.md"]
        assert (outside / "epic-tasks" / "keep.md").read_text() == "keep\n"

    def test_freeze_does_not_follow_symlinked_artifact_dir(
            self, workdir, no_scoring, capsys):
        outside = workdir / "outside-src"
        outside.mkdir()
        (workdir / "artifacts/epic-tasks").rmdir()
        (workdir / "artifacts/epic-tasks").symlink_to(outside)
        _decomposed(workdir, n=1)
        assert "not freezing" in capsys.readouterr().err
        assert not (workdir / "tmp/validated/RHAISTRAT-1/epic-tasks").exists()
        # The refusal is persisted: verify-final must not publish a domain
        # that was never frozen, even though its (symlinked) content scores.
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "refused to freeze RHAISTRAT-1 epic-tasks" \
            in capsys.readouterr().err

    def test_symlinked_artifact_dir_is_not_written_through(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=1)
        outside = workdir / "outside"
        outside.mkdir()
        (outside / "RHAISTRAT-1-E999.md").write_text("late\n")
        real = workdir / "artifacts/epic-tasks"
        moved = workdir / "moved-epic-tasks"
        real.rename(moved)
        real.symlink_to(outside)
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "is a symlink" in capsys.readouterr().err
        # Nothing under the symlink target was removed or created.
        assert [p.name for p in outside.iterdir()] == ["RHAISTRAT-1-E999.md"]

    def test_symlinked_snapshot_dir_is_refused(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=1)
        frozen = workdir / "tmp/validated/RHAISTRAT-1/epic-tasks"
        decoy = workdir / "decoy"
        frozen.rename(decoy)
        frozen.symlink_to(decoy)
        _epic(workdir, "RHAISTRAT-1-E001.md").write_text("late rewrite\n")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "is a symlink" in capsys.readouterr().err
        assert _epic(workdir, "RHAISTRAT-1-E001.md").read_text() \
            == "late rewrite\n"

    def test_symlinked_snapshot_ancestor_is_refused(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=1)
        snap = workdir / "tmp/validated/RHAISTRAT-1"
        decoy = workdir / "decoy-id"
        snap.rename(decoy)
        snap.symlink_to(decoy)
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "is a symlink" in capsys.readouterr().err

    def test_symlinked_frozen_source_is_refused(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=1)
        secret = workdir / "secret.txt"
        secret.write_text("secret\n")
        frozen = (workdir / "tmp/validated/RHAISTRAT-1/epic-tasks"
                  / "RHAISTRAT-1-E001.md")
        frozen.unlink()
        frozen.symlink_to(secret)
        epic = _epic(workdir, "RHAISTRAT-1-E001.md")
        epic.unlink()
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "not regular files" in capsys.readouterr().err
        assert not epic.exists()

    def test_non_regular_frozen_source_is_refused(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=1)
        frozen = (workdir / "tmp/validated/RHAISTRAT-1/epic-tasks"
                  / "RHAISTRAT-1-E001.md")
        frozen.unlink()
        frozen.mkdir()
        _epic(workdir, "RHAISTRAT-1-E001.md").unlink()
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "not regular files" in capsys.readouterr().err

    def test_symlinked_epic_at_freeze_time_blocks_done(
            self, workdir, no_scoring, capsys):
        outside = workdir / "outside.md"
        outside.write_text("untouched\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-1\n")
        _write_epics(workdir, "RHAISTRAT-1", 2)
        epic = _epic(workdir, "RHAISTRAT-1-E002.md")
        epic.unlink()
        epic.symlink_to(outside)
        advance({"phase": "DECOMPOSE"})
        assert "not freezing" in capsys.readouterr().err
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "refused to freeze RHAISTRAT-1 epic-tasks" in err
        assert "RHAISTRAT-1-E002.md is a symlink" in err
        assert outside.read_text() == "untouched\n"

    def test_symlinked_strategy_at_freeze_time_blocks_done(
            self, workdir, no_scoring, capsys):
        outside = workdir / "outside.md"
        outside.write_text("untouched\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-1\n")
        strat = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        strat.parent.mkdir(parents=True, exist_ok=True)
        strat.symlink_to(outside)
        advance({"phase": "FETCH"})
        assert not (workdir / "tmp/validated/RHAISTRAT-1/strat-tasks"
                    / "RHAISTRAT-1.md").exists()
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "refused to freeze RHAISTRAT-1 strat-tasks" \
            in capsys.readouterr().err

    def test_deleted_snapshot_blocks_done(self, workdir, no_scoring, capsys):
        import shutil
        _decomposed(workdir, n=1)
        shutil.rmtree(workdir / "tmp/validated/RHAISTRAT-1")
        _epic(workdir, "RHAISTRAT-1-E001.md").write_text("late rewrite\n")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "snapshot" in capsys.readouterr().err
        assert _epic(workdir, "RHAISTRAT-1-E001.md").read_text() \
            == "late rewrite\n"

    def test_dangling_snapshot_symlink_blocks_done(
            self, workdir, no_scoring, capsys):
        import shutil
        _decomposed(workdir, n=1)
        snap = workdir / "tmp/validated/RHAISTRAT-1/epic-tasks"
        shutil.rmtree(snap)
        snap.symlink_to(workdir / "does-not-exist")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "is a symlink" in capsys.readouterr().err

    def test_null_score_in_validated_state_blocks_done(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=2, fm=UNSCORED)
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "RHAISTRAT-1-E001.md: NULL" in capsys.readouterr().err

    def test_epic_without_frontmatter_blocks_done(self, workdir):
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-1\n")
        _epic(workdir, "RHAISTRAT-1-E001.md").write_text("body only\n")
        with pytest.raises(SystemExit):
            _verify()

    def test_branch_epics_are_checked(self, workdir):
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-1\n")
        _write_md(_epic(workdir, "RHAISTRAT-1-BRANCH-A-E003.md"), UNSCORED)
        with pytest.raises(SystemExit):
            _verify()

    def test_epics_without_signals_and_rationale_files_pass(self, workdir):
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-1\n")
        _write_md(_epic(workdir, "RHAISTRAT-1-E001.md"),
                  {"epic_id": "RHAISTRAT-1-E001", "type": "Implementation"})
        _epic(workdir, "RHAISTRAT-1-E001-ai-signals.md").write_text("| a |\n")
        _verify()

    def test_missing_manifest_blocks_done(self, workdir, capsys):
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "missing or empty" in capsys.readouterr().err

    def test_empty_manifest_blocks_done(self, workdir, capsys):
        (workdir / "tmp/pipeline-all-ids.txt").write_text("\n")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "missing or empty" in capsys.readouterr().err

    def test_removed_manifest_after_freeze_blocks_done(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=1)
        (workdir / "tmp/pipeline-all-ids.txt").unlink()
        _epic(workdir, "RHAISTRAT-1-E001.md").write_text("late rewrite\n")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "RHAISTRAT-1 has a recorded freeze" in capsys.readouterr().err

    def test_truncated_manifest_blocks_done(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, strat_id="RHAISTRAT-1", n=1)
        _decomposed(workdir, strat_id="RHAISTRAT-2", n=1)
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-2\n")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "RHAISTRAT-1 has a recorded freeze" in err
        assert "RHAISTRAT-2 has a recorded freeze" not in err

    def test_unsafe_manifest_id_blocks_done(self, workdir, capsys):
        (workdir / "tmp/pipeline-all-ids.txt").write_text(
            "RHAISTRAT-1\n../escape\n")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "unsafe strategy ID" in capsys.readouterr().err

    def test_refused_freeze_id_missing_from_manifest_blocks_done(
            self, workdir, capsys):
        from pipeline_state import _record_refused_freeze
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-2\n")
        _record_refused_freeze(
            "refused to freeze RHAISTRAT-1 epic-tasks: x is a symlink")
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "RHAISTRAT-1 has a recorded freeze" in capsys.readouterr().err

    def test_rejected_resolution_does_not_resurrect_earlier_attempt(
            self, workdir, no_scoring, monkeypatch):
        """A first attempt was frozen; the retry's repository verification
        rejects the strategy and deletes its artifacts. VERIFY must not
        restore them from the stale snapshot."""
        import pipeline_state
        import repository_resolution
        _decomposed(workdir, n=2)
        _write_md(workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md",
                  {"strat_id": "RHAISTRAT-1", **CLEAN})
        advance({"phase": "REVIEW_DECOMP"})
        monkeypatch.setattr(
            repository_resolution, "verify_strategy",
            lambda strat_id: {"strat_id": strat_id, "verified": False,
                              "errors": ["rejected"]})
        pipeline_state._verify_resolutions(dry_run=False)
        review = workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
        assert not review.exists()
        assert not _epic(workdir, "RHAISTRAT-1-E001.md").exists()
        _verify()
        assert not review.exists()
        assert not _epic(workdir, "RHAISTRAT-1-decomposition.md").exists()
        assert not _epic(workdir, "RHAISTRAT-1-E001.md").exists()
        assert not _epic(workdir, "RHAISTRAT-1-E002.md").exists()

    def test_rejected_resolution_removes_late_rewrites(
            self, workdir, no_scoring, monkeypatch):
        import pipeline_state
        import repository_resolution
        _decomposed(workdir, n=1)
        monkeypatch.setattr(
            repository_resolution, "verify_strategy",
            lambda strat_id: {"strat_id": strat_id, "verified": False,
                              "errors": ["rejected"]})
        pipeline_state._verify_resolutions(dry_run=False)
        _write_epics(workdir, "RHAISTRAT-1", 1, UNSCORED)  # late writer
        _verify()
        assert not _epic(workdir, "RHAISTRAT-1-E001.md").exists()

    def test_invalidate_refuses_symlinked_snapshot(
            self, workdir, no_scoring, capsys):
        import pipeline_state
        outside = workdir / "outside-snap"
        (outside / "epic-tasks").mkdir(parents=True)
        (outside / "epic-tasks" / "keep.md").write_text("keep\n")
        (workdir / "tmp/validated").mkdir(parents=True, exist_ok=True)
        (workdir / "tmp/validated/RHAISTRAT-1").symlink_to(outside)
        pipeline_state._invalidate_snapshots("RHAISTRAT-1")
        assert "not invalidating" in capsys.readouterr().err
        assert (outside / "epic-tasks" / "keep.md").read_text() == "keep\n"
        (workdir / "tmp/pipeline-all-ids.txt").write_text("RHAISTRAT-1\n")
        with pytest.raises(SystemExit):
            _verify()

    def test_review_consumption_does_not_refreeze_epics(
            self, workdir, no_scoring):
        """A decompose writer still running during review cannot get its
        writes frozen by the review wave's consumption."""
        _decomposed(workdir, n=2)
        _epic(workdir, "RHAISTRAT-1-E002.md").unlink()
        _write_md(workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md",
                  {"strat_id": "RHAISTRAT-1", **CLEAN})
        advance({"phase": "REVIEW_DECOMP"})
        _epic(workdir, "RHAISTRAT-1-E001.md").write_text("late\n")
        (workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"
         ).write_text("late review\n")
        _verify()
        assert _epic(workdir, "RHAISTRAT-1-E002.md").exists()
        assert read_frontmatter(
            str(_epic(workdir, "RHAISTRAT-1-E001.md")))[0]["epic_id"]
        review, _ = read_frontmatter(str(
            workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"))
        assert review["score"] == 14

    def test_revise_consumption_refreezes_epics(self, workdir, no_scoring):
        _decomposed(workdir, n=3)
        (workdir / "tmp/pipeline-revise-ids.txt").write_text("RHAISTRAT-1\n")
        _epic(workdir, "RHAISTRAT-1-E003.md").unlink()  # legitimate revise
        advance({"phase": "REVISE_DECOMP"})
        _verify()
        assert not _epic(workdir, "RHAISTRAT-1-E003.md").exists()

    def test_other_ids_and_prefix_ids_untouched(self, workdir, no_scoring):
        _decomposed(workdir, strat_id="RHAISTRAT-1", n=1)
        other = _epic(workdir, "RHAISTRAT-12-E001.md")
        _write_md(other, {"epic_id": "RHAISTRAT-12-E001", **SCORED})
        _verify()
        assert other.exists()

    def test_dry_run_does_not_freeze(self, workdir, no_scoring):
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        advance({"phase": "DECOMPOSE"}, dry_run=True)
        assert not (workdir / "tmp/validated").exists()

    def test_init_clears_previous_freeze(self, workdir, no_scoring):
        from pipeline_state import cmd_init
        _decomposed(workdir, n=1)
        assert (workdir / "tmp/validated").is_dir()
        cmd_init([])
        assert not (workdir / "tmp/validated").exists()


class TestPhaseSkipBlocked:
    def test_set_phase_only_accepts_batch_start(self, workdir, capsys):
        from pipeline_state import cmd_set_phase
        _write_state(workdir, "VERIFY")
        for phase in ("DONE", "REPORT", "QUIESCE", "FETCH", "NOPE"):
            with pytest.raises(SystemExit) as exc:
                cmd_set_phase([phase])
            assert exc.value.code == 1
        with pytest.raises(SystemExit):
            cmd_set_phase([])
        state = yaml.safe_load((workdir / "tmp/pipeline-state.yaml").read_text())
        assert state["phase"] == "VERIFY"
        cmd_set_phase(["BATCH_START"])
        state = yaml.safe_load((workdir / "tmp/pipeline-state.yaml").read_text())
        assert state["phase"] == "BATCH_START"

    def test_set_refuses_phase_key(self, workdir):
        from pipeline_state import cmd_set
        _write_state(workdir, "VERIFY")
        with pytest.raises(SystemExit) as exc:
            cmd_set(["total_batches=3", "phase=DONE"])
        assert exc.value.code == 1
        state = yaml.safe_load((workdir / "tmp/pipeline-state.yaml").read_text())
        assert state["phase"] == "VERIFY"
        assert state["total_batches"] == 1  # refused call saved nothing

    def test_set_still_sets_other_keys(self, workdir):
        from pipeline_state import cmd_set
        _write_state(workdir, "VERIFY")
        cmd_set(["total_batches=3"])
        state = yaml.safe_load((workdir / "tmp/pipeline-state.yaml").read_text())
        assert state["total_batches"] == 3


class TestSecondRestoreAndSeal:
    def test_late_writer_during_verification_fails_verify(
            self, workdir, no_scoring, monkeypatch, capsys):
        """A writer active during the restore is caught by the second pass."""
        import pipeline_state
        _decomposed(workdir, n=1)
        real = pipeline_state._restore_validated
        calls = []

        def restore(ids):
            result = real(ids)
            calls.append(1)
            if len(calls) == 1:  # writer lands right after the first restore
                _epic(workdir, "RHAISTRAT-1-E001.md").write_text("late\n")
            return result
        monkeypatch.setattr(pipeline_state, "_restore_validated", restore)
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "writer still active, quiesce failed" in capsys.readouterr().err
        assert len(calls) == 2

    def test_quiet_verification_passes_second_restore(
            self, workdir, no_scoring, capsys):
        _decomposed(workdir, n=2)
        _epic(workdir, "RHAISTRAT-1-E002.md").unlink()  # late, before verify
        _verify()
        assert "quiesce failed" not in capsys.readouterr().err
        assert _epic(workdir, "RHAISTRAT-1-E002.md").exists()

    def test_verify_seals_validated_domains(self, workdir, no_scoring):
        _decomposed(workdir, n=1)
        (workdir / "artifacts/strat-tasks").mkdir()
        (workdir / "artifacts/strat-tasks/RHAISTRAT-1.md").write_text("s\n")
        _verify()
        for domain in ("epic-tasks", "epic-reviews", "strat-tasks"):
            d = workdir / "artifacts" / domain
            assert d.stat().st_mode & 0o222 == 0, domain
            for f in d.iterdir():
                assert f.stat().st_mode & 0o222 == 0, f
        assert (workdir / "tmp").stat().st_mode & 0o200  # tmp is not sealed

    def test_seal_blocks_late_writer(self, workdir, no_scoring):
        if os.geteuid() == 0:
            pytest.skip("root ignores permission bits")
        _decomposed(workdir, n=1)
        _verify()
        with pytest.raises(PermissionError):
            _epic(workdir, "RHAISTRAT-1-E002.md").write_text("late\n")
        with pytest.raises(PermissionError):
            _epic(workdir, "RHAISTRAT-1-E001.md").write_text("late\n")

    def test_seal_also_applies_when_verify_fails(self, workdir, no_scoring):
        _decomposed(workdir, n=1, fm=UNSCORED)
        with pytest.raises(SystemExit):
            _verify()
        assert (workdir / "artifacts/epic-tasks").stat().st_mode & 0o222 == 0

    def test_seal_skips_symlinked_domain(self, workdir, no_scoring):
        import shutil
        import pipeline_state
        outside = workdir / "outside"
        outside.mkdir()
        (outside / "keep.md").write_text("keep\n")
        shutil.rmtree(workdir / "artifacts/epic-reviews")
        (workdir / "artifacts/epic-reviews").symlink_to(outside)
        pipeline_state._seal_artifacts()
        assert outside.stat().st_mode & 0o200
        assert (outside / "keep.md").stat().st_mode & 0o200

    def test_verify_is_rerunnable_after_seal(self, workdir, no_scoring):
        _decomposed(workdir, n=1)
        _verify()
        _epic(workdir, "RHAISTRAT-1-E001.md")  # sealed; restore must still work
        _verify()

    def test_unseal_is_idempotent(self, workdir, no_scoring):
        from pipeline_state import _unseal_artifacts
        _decomposed(workdir, n=1)
        _unseal_artifacts()  # nothing sealed yet
        _verify()
        _unseal_artifacts()
        _unseal_artifacts()
        d = workdir / "artifacts/epic-tasks"
        assert d.stat().st_mode & 0o200
        assert all(f.stat().st_mode & 0o200 for f in d.iterdir())

    def test_init_unseals(self, workdir, no_scoring):
        from pipeline_state import cmd_init
        _decomposed(workdir, n=1)
        _verify()
        cmd_init([])
        assert (workdir / "artifacts/epic-tasks").stat().st_mode & 0o200
        _epic(workdir, "RHAISTRAT-1-E009.md").write_text("ok\n")

    def test_batch_start_unseals_without_init(self, workdir, no_scoring):
        """Resume paths skip init; BATCH_START must unseal on its own."""
        from pipeline_state import cmd_set_phase
        _decomposed(workdir, n=1)
        _verify()
        _write_state(workdir, "VERIFY")
        cmd_set_phase(["BATCH_START"])
        assert (workdir / "artifacts/epic-tasks").stat().st_mode & 0o200
        _verify()
        assert (workdir / "artifacts/epic-tasks").stat().st_mode & 0o222 == 0
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text("RHAISTRAT-1\n")
        advance({"phase": "BATCH_START", "batch": 0})
        assert (workdir / "artifacts/epic-tasks").stat().st_mode & 0o200
        assert all(f.stat().st_mode & 0o200
                   for f in (workdir / "artifacts/epic-tasks").iterdir())


class TestVerifyFinalSecondPassAndSealErrors:
    def test_second_restore_refusal_fails_verify(
            self, workdir, no_scoring, monkeypatch, capsys):
        """An artifact dir turned into a symlink between the two restores."""
        import shutil
        import pipeline_state
        _decomposed(workdir, n=1)
        outside = workdir / "outside"
        outside.mkdir()
        real = pipeline_state._restore_validated
        calls = []

        def restore(ids):
            result = real(ids)
            calls.append(1)
            if len(calls) == 1:
                assert result[1] == []  # the first pass was clean
                shutil.rmtree(workdir / "artifacts/epic-tasks")
                (workdir / "artifacts/epic-tasks").symlink_to(outside)
            return result
        monkeypatch.setattr(pipeline_state, "_restore_validated", restore)
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "refusing to restore RHAISTRAT-1 epic-tasks" in err
        assert len(calls) == 2

    def test_second_restore_refusal_without_changes_fails_verify(
            self, workdir, no_scoring, monkeypatch, capsys):
        import pipeline_state
        _decomposed(workdir, n=1)
        real = pipeline_state._restore_validated
        calls = []

        def restore(ids):
            calls.append(1)
            if len(calls) == 1:
                return real(ids)
            return [], ["refusing to restore RHAISTRAT-1 epic-tasks: gone"]
        monkeypatch.setattr(pipeline_state, "_restore_validated", restore)
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        assert "refusing to restore RHAISTRAT-1 epic-tasks" in (
            capsys.readouterr().err)

    def test_partial_seal_failure_fails_verify(
            self, workdir, no_scoring, monkeypatch, capsys):
        _decomposed(workdir, n=3)
        real_chmod = os.chmod

        def chmod(path, mode, *args, **kwargs):
            if (str(path).endswith("RHAISTRAT-1-E002.md")
                    and mode & 0o222 == 0):
                raise PermissionError(1, "Operation not permitted", str(path))
            return real_chmod(path, mode, *args, **kwargs)
        monkeypatch.setattr(os, "chmod", chmod)
        with pytest.raises(SystemExit) as exc:
            _verify()
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "could not seal artifacts" in err
        assert "RHAISTRAT-1-E002.md" in err
        # The other paths were still sealed despite the failure.
        assert _epic(workdir, "RHAISTRAT-1-E001.md").stat().st_mode & 0o222 == 0
        assert _epic(workdir, "RHAISTRAT-1-E003.md").stat().st_mode & 0o222 == 0
