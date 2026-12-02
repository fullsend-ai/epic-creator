#!/usr/bin/env python3
"""Tests for scripts/generate_run_report.py — report agrees with artifacts."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import generate_run_report as grr
import pipeline_state

ROOT = Path(__file__).resolve().parents[1]
POST_SCRIPT = ROOT / ".fullsend/epic-creator/post-epic-creator.sh"
_spec = importlib.util.spec_from_file_location(
    "publish_run_report", ROOT / ".fullsend/epic-creator/publish-run-report.py")
publisher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(publisher)

START = "2026-12-02T15:00:00Z"
REPORT = "artifacts/decompose-runs/2026-12-02T15-00-00Z.yaml"
SID = "RHAISTRAT-9002"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for d in ("tmp", "artifacts/epic-reviews", "artifacts/epic-tasks"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "tmp/pipeline-all-ids.txt").write_text(f"{SID}\n")
    return tmp_path


def _write_md(path, data):
    path.write_text("---\n" + yaml.dump(data) + "---\nbody\n")


def _summary(workdir, epic_count):
    _write_md(workdir / f"artifacts/epic-tasks/{SID}-decomposition.md",
              {"parent_strat": SID, "epic_count": epic_count,
               "critical_path_length": 3, "decompose_complete": True})


def _review(workdir, **data):
    _write_md(workdir / f"artifacts/epic-reviews/{SID}-decomp-review.md",
              {"strat_id": SID, **data})


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv",
                        ["generate_run_report.py", "--start-time", START, *args])
    grr.main()


def _row(workdir):
    report = yaml.safe_load((workdir / REPORT).read_text())
    assert report["total"] == len(report["results"]) == 1
    return report["results"][0]


class TestRowsMatchArtifacts:
    def test_failed_review(self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        _run(monkeypatch)
        row = _row(workdir)
        assert (row["epic_count"], row["status"], row["score"]) == (7, "failed", 12)

    def test_passing_review(self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=13, **{"pass": True})
        _run(monkeypatch)
        row = _row(workdir)
        assert (row["status"], row["score"]) == ("passed", 13)

    def test_review_error(self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=0, error="timeout", **{"pass": False})
        _run(monkeypatch)
        row = _row(workdir)
        assert (row["status"], row["error"]) == ("error", "timeout")
        assert "score" not in row

    def test_missing_review(self, workdir, monkeypatch):
        _summary(workdir, 7)
        _run(monkeypatch)
        row = _row(workdir)
        assert (row["status"], row["epic_count"]) == ("decomposed", 7)
        assert "score" not in row

    def test_non_boolean_pass_is_failed(self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": "yes"})
        _run(monkeypatch)
        assert _row(workdir)["status"] == "failed"

    def test_summary_without_epic_count_is_not_invented(self, workdir,
                                                         monkeypatch):
        _write_md(workdir / f"artifacts/epic-tasks/{SID}-decomposition.md",
                  {"parent_strat": SID})
        _run(monkeypatch)
        assert "epic_count" not in _row(workdir)


class TestConsistencyCheck:
    def test_check_passes_on_fresh_report(self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        _run(monkeypatch)
        _run(monkeypatch, "--check")

    def test_check_fails_after_artifacts_change(self, workdir, monkeypatch,
                                                capsys):
        # Report written from an earlier snapshot (12 epics, passing 13),
        # then a revise + re-review changed the summary and review.
        _summary(workdir, 12)
        _review(workdir, score=13, **{"pass": True})
        _run(monkeypatch)
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, "--check")
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "epic_count=12" in err
        assert "score=13" in err
        assert "status='passed'" in err

    def _write_report_rows(self, workdir, rows, total=1):
        path = workdir / REPORT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.dump({"started": START, "total": total,
                                   "results": rows}))

    def test_check_fails_on_duplicate_contradictory_rows(
            self, workdir, monkeypatch, capsys):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        stale = {"strat_id": SID, "status": "passed", "epic_count": 12,
                 "score": 13}
        current = {"strat_id": SID, "status": "failed", "epic_count": 7,
                   "score": 12}
        self._write_report_rows(workdir, [stale, current])
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, "--check")
        assert exc.value.code == 1
        assert "2 results rows" in capsys.readouterr().err

    def test_check_fails_on_unexpected_row(self, workdir, monkeypatch,
                                           capsys):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        current = {"strat_id": SID, "status": "failed", "epic_count": 7,
                   "score": 12}
        extra = {"strat_id": "RHAISTRAT-9999", "status": "missing"}
        self._write_report_rows(workdir, [current, extra])
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, "--check")
        assert exc.value.code == 1
        assert "RHAISTRAT-9999" in capsys.readouterr().err

    def test_check_fails_on_non_mapping_row(self, workdir, monkeypatch,
                                            capsys):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        current = {"strat_id": SID, "status": "failed", "epic_count": 7,
                   "score": 12}
        self._write_report_rows(workdir, [current, "garbage"])
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, "--check")
        assert exc.value.code == 1
        assert "not a mapping" in capsys.readouterr().err

    def test_stale_duplicate_row_report_is_regenerated_before_done(
            self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        stale = {"strat_id": SID, "status": "passed", "epic_count": 12,
                 "score": 13}
        current = {"strat_id": SID, "status": "failed", "epic_count": 7,
                   "score": 12}
        self._write_report_rows(workdir, [stale, current])
        ran = []
        monkeypatch.setattr(pipeline_state, "_run_script", ran.append)
        nxt, _ = pipeline_state.advance(
            {"phase": "REPORT", "start_time": START, "batch_size": 25})
        assert nxt == "DONE"
        assert len(ran) == 1

    def test_check_fails_when_report_missing(self, workdir, monkeypatch):
        _summary(workdir, 7)
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, "--check")
        assert exc.value.code == 1

    def test_regenerate_retries_when_artifacts_change_mid_write(
            self, workdir, monkeypatch):
        _summary(workdir, 12)
        _review(workdir, score=13, **{"pass": True})
        real_write = grr._write_report
        calls = []

        def write_then_revise(path, report):
            real_write(path, report)
            if not calls:
                # A late revise/re-review lands right after the first write.
                _summary(workdir, 7)
                _review(workdir, score=12, **{"pass": False})
            calls.append(path)

        monkeypatch.setattr(grr, "_write_report", write_then_revise)
        _run(monkeypatch)
        assert len(calls) == 2
        row = _row(workdir)
        assert (row["epic_count"], row["status"], row["score"]) == (7, "failed", 12)

    def test_regenerate_fails_and_removes_report_if_never_stable(
            self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        monkeypatch.setattr(grr, "build_results",
                            lambda ids: [{"strat_id": SID, "status": "passed",
                                          "epic_count": 12, "score": 13}])
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch)
        assert exc.value.code == 1
        assert not (workdir / REPORT).exists()


class TestReportPhaseVerifies:
    STATE = {"phase": "REPORT", "start_time": START, "batch_size": 25}

    def test_consistent_report_advances_without_regenerating(
            self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        _run(monkeypatch)
        ran = []
        monkeypatch.setattr(pipeline_state, "_run_script", ran.append)
        nxt, _ = pipeline_state.advance(dict(self.STATE))
        assert nxt == "DONE"
        assert ran == []

    def test_stale_report_is_regenerated_before_done(self, workdir,
                                                     monkeypatch):
        _summary(workdir, 12)
        _review(workdir, score=13, **{"pass": True})
        _run(monkeypatch)
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        ran = []
        monkeypatch.setattr(pipeline_state, "_run_script", ran.append)
        nxt, _ = pipeline_state.advance(dict(self.STATE))
        assert nxt == "DONE"
        assert len(ran) == 1
        assert ran[0].startswith("python3 scripts/generate_run_report.py")
        assert f"--start-time {START}" in ran[0]

    def test_dry_run_does_not_verify(self, workdir, monkeypatch):
        ran = []
        monkeypatch.setattr(pipeline_state, "_run_script", ran.append)
        nxt, _ = pipeline_state.advance(dict(self.STATE), dry_run=True)
        assert nxt == "DONE"
        assert ran == []


class TestArtifactValidation:
    """Malformed artifacts are controlled failures, never plausible rows."""

    @pytest.mark.parametrize("content", [
        "no frontmatter at all\n",
        "---\n: [unclosed\n---\nbody\n",
        "---\n- just\n- a list\n---\nbody\n",
    ])
    def test_malformed_review_frontmatter_fails(self, workdir, monkeypatch,
                                                capsys, content):
        _summary(workdir, 7)
        (workdir / f"artifacts/epic-reviews/{SID}-decomp-review.md"
         ).write_text(content)
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch)
        assert exc.value.code == 1
        assert "Cannot build run report" in capsys.readouterr().err
        assert not (workdir / REPORT).exists()

    def test_malformed_summary_frontmatter_fails(self, workdir, monkeypatch):
        (workdir / f"artifacts/epic-tasks/{SID}-decomposition.md"
         ).write_text("not frontmatter\n")
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch)
        assert exc.value.code == 1

    @pytest.mark.parametrize("score", ["12", 12.5, None, True, [12]])
    def test_non_integer_score_fails(self, workdir, monkeypatch, score):
        _summary(workdir, 7)
        _review(workdir, score=score, **{"pass": False})
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch)
        assert exc.value.code == 1
        assert not (workdir / REPORT).exists()

    def test_non_integer_epic_count_fails(self, workdir, monkeypatch):
        _summary(workdir, "seven")
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch)
        assert exc.value.code == 1

    def test_failure_removes_previous_report(self, workdir, monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        _run(monkeypatch)
        assert (workdir / REPORT).exists()
        _review(workdir, score="x", **{"pass": False})
        with pytest.raises(SystemExit):
            _run(monkeypatch)
        assert not (workdir / REPORT).exists()

    def test_check_reports_malformed_artifact_as_problem(self, workdir,
                                                         monkeypatch):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        _run(monkeypatch)
        _review(workdir, score="x", **{"pass": False})
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, "--check")
        assert exc.value.code == 1


class TestIdsAndRows:
    def _rows_report(self, workdir, rows):
        path = workdir / REPORT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.dump({"started": START, "total": 1,
                                   "results": rows}))

    def test_unhashable_strat_id_is_a_problem_not_a_crash(self, workdir):
        _summary(workdir, 7)
        problems = grr.find_mismatches(
            [{"strat_id": [SID], "status": "failed"}], [SID])
        assert any("invalid strat_id" in p for p in problems)
        assert any("no results row" in p for p in problems)

    def test_check_with_unhashable_strat_id_exits_cleanly(
            self, workdir, monkeypatch):
        _summary(workdir, 7)
        self._rows_report(workdir, [{"strat_id": [SID], "status": "failed"}])
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, "--check")
        assert exc.value.code == 1

    def test_duplicate_rows_are_flagged_with_hidden_earlier_row(self, workdir):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        stale = {"strat_id": SID, "status": "passed", "epic_count": 12,
                 "score": 13}
        current = grr.build_row(SID)
        problems = grr.find_mismatches([stale, current], [SID])
        assert problems == [f"{SID}: 2 results rows in report, expected 1"]

    def test_duplicate_input_ids_are_rejected(self, workdir, monkeypatch,
                                              capsys):
        _summary(workdir, 7)
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, SID, SID)
        assert exc.value.code == 1
        assert "duplicate strategy ID" in capsys.readouterr().err
        assert not (workdir / REPORT).exists()

    @pytest.mark.parametrize("bad", ["../etc/passwd", "RHAISTRAT-x", ""])
    def test_invalid_input_ids_are_rejected(self, workdir, monkeypatch, bad):
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, SID, bad or "RHAISTRAT-")
        assert exc.value.code == 1


class TestWriteReport:
    def test_temp_file_is_unique_and_not_left_behind(self, workdir):
        path = str(workdir / REPORT)
        grr._write_report(path, {"a": 1})
        grr._write_report(path, {"a": 2})
        assert sorted(os.listdir(os.path.dirname(path))) == [
            os.path.basename(path)]
        assert yaml.safe_load(open(path)) == {"a": 2}

    def test_fixed_tmp_name_symlink_is_not_followed(self, workdir):
        path = workdir / REPORT
        path.parent.mkdir(parents=True)
        victim = workdir / "victim.txt"
        victim.write_text("keep\n")
        (path.parent / (path.name + ".tmp")).symlink_to(victim)
        grr._write_report(str(path), {"a": 1})
        assert victim.read_text() == "keep\n"
        assert yaml.safe_load(path.read_text()) == {"a": 1}

    def test_non_regular_destination_is_refused(self, workdir):
        path = workdir / REPORT
        path.mkdir(parents=True)
        with pytest.raises(grr.ArtifactError):
            grr._write_report(str(path), {"a": 1})
        assert sorted(os.listdir(path.parent)) == [path.name]

    def test_symlinked_report_is_not_trusted_by_check(self, workdir):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})
        real = workdir / "real.yaml"
        real.write_text(yaml.dump({"total": 1, "results": [grr.build_row(SID)]}))
        (workdir / REPORT).parent.mkdir(parents=True)
        (workdir / REPORT).symlink_to(real)
        assert grr.check_report(REPORT, [SID]) == [
            f"report {REPORT} is not a regular file"]


def _pipeline(workdir, *args):
    return subprocess.run(
        [sys.executable, "scripts/pipeline_state.py", *args], cwd=workdir,
        capture_output=True, text=True, timeout=60)


def _publish_with_post_script(tmp_path, sandbox_repo):
    """Run the real post-script: sandbox exit -> artifacts copied -> publish."""
    iteration = tmp_path / "iteration"
    output = iteration / "output"
    output.mkdir(parents=True)
    (output / "agent-result.json").write_text(json.dumps({
        "action": "completed", "pipeline": "epic-decompose",
        "summary": "s", "errors": []}))
    target = tmp_path / "target"
    target.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
           "FULLSEND_VALIDATED_ITERATION_DIR": str(output),
           "REPO_DIR": str(sandbox_repo), "TARGET_REPO_DIR": str(target)}
    result = subprocess.run(["bash", str(POST_SCRIPT)], cwd=iteration, env=env,
                            capture_output=True, text=True, timeout=60)
    return target, result


@pytest.fixture
def pipeline_dir(workdir):
    shutil.copytree(ROOT / "scripts", workdir / "scripts",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (workdir / "tmp/pipeline-state.yaml").write_text(yaml.dump({
        "phase": "REPORT", "batch": 1, "total_batches": 1, "headless": True,
        "announce_complete": False, "batch_size": 25, "start_time": START,
        "retry_cycle": 0}))
    return workdir


class TestLateWriterAfterDone:
    """The #72 sequence: a background writer overwrites artifacts after DONE.

    Reaching DONE validates the then-consistent state (12 epics / 13 /
    passed); the late writes (7 epics / 12 / failed) land afterwards.  The
    published report is the one the post-script leaves in the target repo.
    """

    def _reach_done(self, workdir):
        _summary(workdir, 12)
        _review(workdir, score=13, **{"pass": True})
        assert "run_script" in _pipeline(workdir, "next-action").stdout
        assert _pipeline(workdir, "run-phase").returncode == 0
        assert _pipeline(workdir, "next-action").returncode == 0
        assert _pipeline(workdir, "get-phase").stdout.strip() == "DONE"
        row = _row(workdir)
        assert (row["epic_count"], row["status"], row["score"]) == (
            12, "passed", 13)

    def _late_writes(self, workdir):
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})

    def test_late_writes_do_not_leave_a_contradicting_published_report(
            self, pipeline_dir, tmp_path, monkeypatch):
        self._reach_done(pipeline_dir)
        self._late_writes(pipeline_dir)
        # The in-sandbox report is now stale: this is what used to publish.
        assert grr.check_report(REPORT, [SID]) != []
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr + result.stdout
        published = yaml.safe_load((target / REPORT).read_text())
        assert published["results"] == [
            {"strat_id": SID, "status": "failed", "epic_count": 7,
             "score": 12}]
        # And it matches the published artifacts, checked independently.
        monkeypatch.chdir(target)
        assert grr.check_report(REPORT, [SID]) == []

    def test_direct_set_phase_done_bypass_is_also_covered(
            self, pipeline_dir, tmp_path):
        _summary(pipeline_dir, 12)
        _review(pipeline_dir, score=13, **{"pass": True})
        assert _pipeline(pipeline_dir, "set-phase", "DONE").returncode == 0
        assert not (pipeline_dir / REPORT).exists()
        self._late_writes(pipeline_dir)
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr + result.stdout
        row = yaml.safe_load((target / REPORT).read_text())["results"][0]
        assert (row["epic_count"], row["status"], row["score"]) == (
            7, "failed", 12)

    def test_unpublishable_artifacts_fail_the_post_script(
            self, pipeline_dir, tmp_path):
        self._reach_done(pipeline_dir)
        _review(pipeline_dir, score="x", **{"pass": True})
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert not (target / REPORT).exists()

    def test_symlinked_artifact_is_refused(self, pipeline_dir, tmp_path):
        self._reach_done(pipeline_dir)
        review = pipeline_dir / f"artifacts/epic-reviews/{SID}-decomp-review.md"
        secret = tmp_path / "secret.md"
        secret.write_text("---\nscore: 1\npass: true\n---\n")
        review.unlink()
        review.symlink_to(secret)
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert "symlink" in result.stderr
        assert not (target / REPORT).exists()

    def test_completed_run_without_ids_fails_closed(self, pipeline_dir,
                                                    tmp_path):
        self._reach_done(pipeline_dir)
        (pipeline_dir / "tmp/pipeline-all-ids.txt").unlink()
        _, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0


class TestPublisherMatchesGenerator:
    """publish-run-report.py duplicates build_row(); pin them together."""

    CASES = [
        ({"epic_count": 7}, {"score": 12, "pass": False}),
        ({"epic_count": 7}, {"score": 13, "pass": True}),
        ({"epic_count": 7}, {"score": 0, "pass": False, "error": "timeout"}),
        ({"epic_count": 7}, None),
        ({"parent_strat": SID}, None),
        (None, {"score": 5, "pass": "yes"}),
        (None, None),
    ]

    @pytest.mark.parametrize("summary,review", CASES)
    def test_same_rows(self, workdir, summary, review):
        if summary is not None:
            _write_md(workdir / f"artifacts/epic-tasks/{SID}-decomposition.md",
                      summary)
        if review is not None:
            _review(workdir, **review)
        assert publisher.build_row(str(workdir), SID) == grr.build_row(SID)

    @pytest.mark.parametrize("review", [{"score": "x", "pass": True},
                                        {"pass": True}])
    def test_same_rejections(self, workdir, review):
        _review(workdir, **review)
        with pytest.raises(grr.ArtifactError):
            grr.build_row(SID)
        with pytest.raises(publisher.ReportError):
            publisher.build_row(str(workdir), SID)
