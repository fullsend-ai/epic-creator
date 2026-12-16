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
PUBLISHER = ROOT / ".fullsend/epic-creator/publish-run-report.py"
VALIDATOR = ROOT / ".fullsend/epic-creator/validate-output-schema.sh"
SCHEMA = ROOT / ".fullsend/epic-creator/result.schema.json"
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
    # The validated-state drift check applies only to runs that consumed an
    # agent phase (state["validated_manifest"]), which these fixtures don't.
    # Drift behavior is covered in tests/test_manifest_drift.py.
    return tmp_path


def _write_md(path, data):
    path.write_text("---\n" + yaml.dump(data) + "---\nbody\n")


OTHER = "RHAISTRAT-9003"


def _summary(workdir, epic_count, sid=SID):
    _write_md(workdir / f"artifacts/epic-tasks/{sid}-decomposition.md",
              {"parent_strat": sid, "epic_count": epic_count,
               "critical_path_length": 3, "decompose_complete": True})
    # The publish-path gate (#85) requires the tree to carry exactly the
    # claimed epics, so fixtures that model a publish flow must write them.
    for i in range(1, (epic_count if isinstance(epic_count, int) else 0) + 1):
        _write_md(workdir / f"artifacts/epic-tasks/{sid}-E{i:03d}.md",
                  {"epic_id": f"{sid}-E{i:03d}"})


def _review(workdir, sid=SID, **data):
    _write_md(workdir / f"artifacts/epic-reviews/{sid}-decomp-review.md",
              {"strat_id": sid, **data})


def _make_done_with_two_ids(workdir):
    """Force the state file into DONE for the two-strategy fixture
    (set-phase refuses DONE, issue #85)."""
    path = workdir / "tmp/pipeline-state.yaml"
    state = yaml.safe_load(path.read_text())
    state["phase"] = "DONE"
    path.write_text(yaml.dump(state))
    (workdir / "tmp/pipeline-all-ids.txt").write_text(
        f"{SID}\n{OTHER}\n")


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


def _iteration_dir(tmp_path):
    iteration = tmp_path / "iteration"
    output = iteration / "output"
    output.mkdir(parents=True, exist_ok=True)
    (output / "agent-result.json").write_text(json.dumps({
        "action": "completed", "pipeline": "epic-decompose",
        "summary": "s", "errors": []}))
    return iteration, output


def _publish_with_post_script(tmp_path, sandbox_repo, post_script=POST_SCRIPT,
                              path_prefix=None):
    """Run the real post-script: publish from the extracted repo, then copy."""
    iteration, output = _iteration_dir(tmp_path)
    target = tmp_path / "target"
    target.mkdir(exist_ok=True)
    path = os.environ["PATH"]
    if path_prefix is not None:
        path = f"{path_prefix}{os.pathsep}{path}"
    env = {"PATH": path, "HOME": str(tmp_path),
           "FULLSEND_VALIDATED_ITERATION_DIR": str(output),
           "REPO_DIR": str(sandbox_repo), "TARGET_REPO_DIR": str(target)}
    result = subprocess.run(["bash", str(post_script)], cwd=iteration, env=env,
                            capture_output=True, text=True, timeout=60)
    return target, result


def _validate(tmp_path, downloaded_repo):
    """Run the real validation_loop script against the downloaded repo."""
    iteration, _ = _iteration_dir(tmp_path)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
           "FULLSEND_OUTPUT_SCHEMA": str(SCHEMA),
           "TARGET_REPO_DIR": str(downloaded_repo)}
    return subprocess.run(["bash", str(VALIDATOR)], cwd=iteration, env=env,
                          capture_output=True, text=True, timeout=60)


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
        # A coherent rewrite downsizes: the summary claims 7 epics and the
        # tree carries 7. A tree that claims a count it does not carry is
        # the #85 deletion case, which the publish gate refuses outright.
        for i in range(8, 13):
            (workdir / f"artifacts/epic-tasks/{SID}-E{i:03d}.md").unlink()
        _summary(workdir, 7)
        _review(workdir, score=12, **{"pass": False})

    def _force_done(self, workdir):
        # set-phase refuses DONE (issue #85), so a state that skipped REPORT
        # is simulated by editing the state file directly.
        path = workdir / "tmp/pipeline-state.yaml"
        state = yaml.safe_load(path.read_text())
        state["phase"] = "DONE"
        path.write_text(yaml.dump(state))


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


    def test_publisher_writes_report_when_none_exists(
            self, pipeline_dir, tmp_path):
        """The publisher alone does not need REPORT to have run.

        A state that skipped REPORT never reaches publication in Fullsend
        (the validator gate fails it — see the validator-gate test below);
        the publisher still regenerates the report the state promised.
        """
        _summary(pipeline_dir, 12)
        _review(pipeline_dir, score=13, **{"pass": True})
        self._force_done(pipeline_dir)
        assert not (pipeline_dir / REPORT).exists()
        self._late_writes(pipeline_dir)
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr + result.stdout
        row = yaml.safe_load((target / REPORT).read_text())["results"][0]
        assert (row["epic_count"], row["status"], row["score"]) == (
            7, "failed", 12)

    def test_validator_gate_blocks_done_without_report(
            self, pipeline_dir, tmp_path):
        """The real gate: a DONE state with no report fails validation."""
        _summary(pipeline_dir, 12)
        _review(pipeline_dir, score=13, **{"pass": True})
        self._force_done(pipeline_dir)
        result = _validate(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert "run report is missing" in result.stdout

    def test_validator_gate_passes_stale_report_and_publisher_repairs_it(
            self, pipeline_dir, tmp_path):
        self._reach_done(pipeline_dir)
        self._late_writes(pipeline_dir)
        # A report exists, so the validator cannot see that it is stale ...
        result = _validate(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stdout
        # ... which is why publication regenerates it.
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


    def test_publisher_failure_leaves_previous_target_untouched(
            self, pipeline_dir, tmp_path):
        """Verify-then-copy: a failed publisher must not replace the target."""
        self._reach_done(pipeline_dir)
        _review(pipeline_dir, score="x", **{"pass": True})
        target = tmp_path / "target"
        (target / "tmp").mkdir(parents=True)
        (target / "artifacts/decompose-runs").mkdir(parents=True)
        (target / "tmp/marker").write_text("previous tmp")
        (target / REPORT).write_text("previous report\n")
        _, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert (target / "tmp/marker").read_text() == "previous tmp"
        assert (target / REPORT).read_text() == "previous report\n"
        assert not (target / "tmp/pipeline-state.yaml").exists()
        assert not (target / "artifacts/epic-tasks").exists()


    def test_publish_gate_refuses_a_deleted_epic_file(
            self, pipeline_dir, tmp_path):
        """#85: the tree must carry what its summary claims. A deletion after
        the summary was written is the case-002 damage shape; the publisher
        must refuse the whole snapshot, not regenerate a report around it."""
        self._reach_done(pipeline_dir)
        (pipeline_dir / f"artifacts/epic-tasks/{SID}-E012.md").unlink()
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert "epic_count is 12 but artifacts/epic-tasks holds 11" in (
            result.stderr + result.stdout)
        # No report was published for the contradictory tree.
        assert not (target / REPORT).exists()


    def test_publish_gate_refuses_a_summary_without_a_count(
            self, pipeline_dir, tmp_path):
        """#85: an existing summary reaching publication without its required
        epic_count is an invalid snapshot, not an exempt strategy."""
        self._reach_done(pipeline_dir)
        _write_md(pipeline_dir / f"artifacts/epic-tasks/{SID}-decomposition.md",
                  {"parent_strat": SID, "critical_path_length": 3,
                   "decompose_complete": True})
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert "published without an integer epic_count" in (
            result.stderr + result.stdout)


    def test_publish_allows_a_capped_error_row_beside_a_healthy_row(
            self, pipeline_dir, tmp_path):
        """A decompose-capped strategy (partial tree, stale claim,
        non-passing error review) must not strand the healthy strategy
        in the same run (#85)."""
        # Healthy strategy: 12 claimed / 12 on disk, passing review.
        _summary(pipeline_dir, 12, sid=OTHER)
        _review(pipeline_dir, sid=OTHER, score=13, **{"pass": True})
        # Capped strategy: 6 claimed / 2 on disk, cap stub review.
        _summary(pipeline_dir, 6, sid=SID)
        for i in range(3, 7):
            (pipeline_dir / f"artifacts/epic-tasks/{SID}-E{i:03d}.md"
             ).unlink()
        _review(pipeline_dir, sid=SID, error="launch cap: DECOMPOSE,"
                " 3 attempts without completing", score=0,
                **{"pass": False}, recommendation="revise")
        _make_done_with_two_ids(pipeline_dir)
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr + result.stdout
        report = yaml.safe_load((target / REPORT).read_text())
        rows = {r["strat_id"]: r for r in report["results"]}
        assert rows[OTHER]["status"] == "passed"
        assert rows[SID]["status"] == "error"
        assert "launch cap" in rows[SID]["error"]


    def test_publish_refuses_a_passing_capped_row_beside_a_healthy_row(
            self, pipeline_dir, tmp_path):
        """A capped row that claims pass: true is indistinguishable from a
        tampered tree: the gate refuses the whole snapshot (#85)."""
        _summary(pipeline_dir, 12, sid=OTHER)
        _review(pipeline_dir, sid=OTHER, score=13, **{"pass": True})
        _summary(pipeline_dir, 6, sid=SID)
        for i in range(3, 7):
            (pipeline_dir / f"artifacts/epic-tasks/{SID}-E{i:03d}.md"
             ).unlink()
        _review(pipeline_dir, sid=SID, error="launch cap: DECOMPOSE,"
                " 3 attempts without completing", score=0,
                **{"pass": True}, recommendation="revise")
        _make_done_with_two_ids(pipeline_dir)
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert "epic_count is 6 but artifacts/epic-tasks holds 2" in (
            result.stderr + result.stdout)
        assert not (target / REPORT).exists()


    def test_publish_fails_closed_when_the_epic_dir_is_gone(
            self, pipeline_dir, tmp_path):
        """#85: a tree that cannot be verified must never publish. The row
        builder refuses the gutted tree outright; the enumeration path's
        own fail-closed behavior is covered by
        test_count_epic_files_fails_closed."""
        self._reach_done(pipeline_dir)
        shutil.rmtree(pipeline_dir / "artifacts" / "epic-tasks")
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert "FAIL: cannot publish a consistent run report" in (
            result.stderr + result.stdout)


    def test_publish_allows_an_error_review_without_a_summary(
            self, pipeline_dir, tmp_path):
        """An error review with no decomposition summary is a supported row
        (status "error", no epic_count); it must not block publication."""
        self._reach_done(pipeline_dir)
        (pipeline_dir / f"artifacts/epic-tasks/{SID}-decomposition.md"
         ).unlink()
        for i in range(1, 13):
            (pipeline_dir / f"artifacts/epic-tasks/{SID}-E{i:03d}.md"
             ).unlink()
        _review(pipeline_dir, error="decomposition summary missing",
                score=0, **{"pass": False})
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr + result.stdout
        assert (target / REPORT).exists()


    def test_publish_allows_a_nonpassing_error_review_without_a_count(
            self, pipeline_dir, tmp_path):
        """A non-passing error row is a recorded failure, not a completion
        claim (#85): the count check does not apply to it, so it must not
        strand the batch. The row still carries status "error"."""
        self._reach_done(pipeline_dir)
        _write_md(pipeline_dir / f"artifacts/epic-tasks/{SID}-decomposition.md",
                  {"parent_strat": SID, "critical_path_length": 3,
                   "decompose_complete": True})
        _review(pipeline_dir, error="timeout", score=0, **{"pass": False})
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr + result.stdout
        assert (target / REPORT).exists()


    def test_publish_refuses_a_passing_error_review_without_a_count(
            self, pipeline_dir, tmp_path):
        """An error row that claims pass: true is indistinguishable from a
        tampered tree from outside the sandbox: the epic-count gate stays
        fully strict on it (#85)."""
        self._reach_done(pipeline_dir)
        _write_md(pipeline_dir / f"artifacts/epic-tasks/{SID}-decomposition.md",
                  {"parent_strat": SID, "critical_path_length": 3,
                   "decompose_complete": True})
        _review(pipeline_dir, error="timeout", score=0, **{"pass": True})
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode != 0
        assert "published without an integer epic_count" in (
            result.stderr + result.stdout)


    def test_publisher_crash_leaves_previous_target_untouched(
            self, pipeline_dir, tmp_path):
        """Even a publisher that dies outside its own cleanup handler."""
        self._reach_done(pipeline_dir)
        target = tmp_path / "target"
        (target / "tmp").mkdir(parents=True)
        (target / "tmp/marker").write_text("previous tmp")
        (target / REPORT).parent.mkdir(parents=True)
        (target / REPORT).write_text("previous report\n")
        broken = tmp_path / "hook"
        shutil.copytree(POST_SCRIPT.parent, broken)
        (broken / "publish-run-report.py").write_text(
            "raise SystemExit(70)\n")
        _, result = _publish_with_post_script(
            tmp_path, pipeline_dir, broken / POST_SCRIPT.name)
        assert result.returncode != 0
        assert (target / "tmp/marker").read_text() == "previous tmp"
        assert (target / REPORT).read_text() == "previous report\n"


    def test_copy_failure_after_report_staged_leaves_target_untouched(
            self, pipeline_dir, tmp_path):
        """The report is published, then copying artifacts/ fails midway.

        The artifacts/ copy completes its files and then exits nonzero, as a
        full disk or a vanished file would.  The live tmp/ and artifacts/
        must stay exactly as they were: no new report beside old summaries.
        """
        self._reach_done(pipeline_dir)
        target = tmp_path / "target"
        (target / "tmp").mkdir(parents=True)
        (target / "tmp/marker").write_text("previous tmp")
        (target / REPORT).parent.mkdir(parents=True)
        (target / REPORT).write_text("previous report\n")
        (target / "artifacts/epic-tasks").mkdir(parents=True)
        (target / "artifacts/epic-tasks/old.md").write_text("old summary")
        bin_dir = tmp_path / "failing-bin"
        bin_dir.mkdir()
        fake_cp = bin_dir / "cp"
        fake_cp.write_text(
            "#!/bin/sh\n"
            f"{shutil.which('cp')} \"$@\" || exit $?\n"
            "for a in \"$@\"; do\n"
            "  case \"$a\" in */artifacts) exit 1 ;; esac\n"
            "done\n")
        fake_cp.chmod(0o755)
        _, result = _publish_with_post_script(
            tmp_path, pipeline_dir, path_prefix=str(bin_dir))
        assert result.returncode != 0
        assert (target / "tmp/marker").read_text() == "previous tmp"
        assert (target / REPORT).read_text() == "previous report\n"
        assert (target / "artifacts/epic-tasks/old.md").read_text() == (
            "old summary")
        assert not (target / "tmp/pipeline-state.yaml").exists()
        assert not list(target.glob(".epic-creator-stage.*"))

    def _signalling_mv(self, tmp_path, fail_restore=False):
        """A mv that signals the hook right after the first tree moves aside.

        The signal is sent once tmp/ has been renamed into the staging
        directory's old/ and before the new tmp/ is installed.  With
        fail_restore, moving anything back out of old/ also fails, as a
        recovery that cannot complete would.
        """
        bin_dir = tmp_path / "signal-bin"
        bin_dir.mkdir()
        fake_mv = bin_dir / "mv"
        restore_guard = (
            "case \"$2\" in */old/*) exit 1 ;; esac\n" if fail_restore else "")
        fake_mv.write_text(
            "#!/bin/sh\n"
            + restore_guard +
            f"{shutil.which('mv')} \"$@\" || exit $?\n"
            "case \"$3\" in */old/tmp) kill -TERM $PPID ;; esac\n")
        fake_mv.chmod(0o755)
        return str(bin_dir)

    def _previous_target(self, tmp_path):
        target = tmp_path / "target"
        (target / "tmp").mkdir(parents=True)
        (target / "tmp/marker").write_text("previous tmp")
        (target / "artifacts/epic-tasks").mkdir(parents=True)
        (target / "artifacts/epic-tasks/old.md").write_text("old summary")
        (target / REPORT).parent.mkdir(parents=True)
        (target / REPORT).write_text("previous report\n")
        return target


    def test_signal_during_swap_rolls_back_and_cleans_stage(
            self, pipeline_dir, tmp_path):
        """TERM after the first tree moved aside restores the previous trees."""
        self._reach_done(pipeline_dir)
        target = self._previous_target(tmp_path)
        _, result = _publish_with_post_script(
            tmp_path, pipeline_dir,
            path_prefix=self._signalling_mv(tmp_path))
        assert result.returncode == 143, result.stderr
        assert (target / "tmp/marker").read_text() == "previous tmp"
        assert (target / "artifacts/epic-tasks/old.md").read_text() == (
            "old summary")
        assert (target / REPORT).read_text() == "previous report\n"
        assert not (target / "tmp/pipeline-state.yaml").exists()
        assert not list(target.glob(".epic-creator-stage.*"))


    def test_signal_with_failed_recovery_keeps_the_only_backup(
            self, pipeline_dir, tmp_path):
        """If rollback cannot restore the backup, the stage must survive."""
        self._reach_done(pipeline_dir)
        target = self._previous_target(tmp_path)
        _, result = _publish_with_post_script(
            tmp_path, pipeline_dir,
            path_prefix=self._signalling_mv(tmp_path, fail_restore=True))
        assert result.returncode != 0
        stages = list(target.glob(".epic-creator-stage.*"))
        assert len(stages) == 1
        assert (stages[0] / "old/tmp/marker").read_text() == "previous tmp"
        assert "manual recovery" in result.stderr


    def test_failed_rollback_removal_keeps_backup_untouched(
            self, pipeline_dir, tmp_path):
        """If the installed tree cannot be removed, the backup is not moved.

        TERM arrives after the new tmp/ is installed.  Rollback's removal of
        it fails but leaves the directory in place; a restoring mv would then
        nest the backup inside it (tmp/tmp) and take it out of the stage.
        """
        self._reach_done(pipeline_dir)
        target = self._previous_target(tmp_path)
        bin_dir = tmp_path / "failing-rm-bin"
        bin_dir.mkdir()
        fake_mv = bin_dir / "mv"
        fake_mv.write_text(
            "#!/bin/sh\n"
            f"{shutil.which('mv')} \"$@\" || exit $?\n"
            "case \"$2\" in */new/tmp) kill -TERM $PPID ;; esac\n")
        fake_mv.chmod(0o755)
        fake_rm = bin_dir / "rm"
        fake_rm.write_text(
            "#!/bin/sh\n"
            "for a in \"$@\"; do\n"
            "  case \"$a\" in */target/tmp) exit 1 ;; esac\n"
            "done\n"
            f"exec {shutil.which('rm')} \"$@\"\n")
        fake_rm.chmod(0o755)
        _, result = _publish_with_post_script(
            tmp_path, pipeline_dir, path_prefix=str(bin_dir))
        assert result.returncode != 0
        stages = list(target.glob(".epic-creator-stage.*"))
        assert len(stages) == 1
        assert (stages[0] / "old/tmp/marker").read_text() == "previous tmp"
        assert not (target / "tmp/tmp").exists()
        assert not (target / "tmp/marker").exists()
        assert "manual recovery" in result.stderr


    def test_successful_publish_replaces_tree_and_cleans_stage(
            self, pipeline_dir, tmp_path):
        self._reach_done(pipeline_dir)
        target = tmp_path / "target"
        (target / "artifacts").mkdir(parents=True)
        (target / "artifacts/stale.md").write_text("stale")
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr
        assert (target / REPORT).exists()
        assert not (target / "artifacts/stale.md").exists()
        assert not list(target.glob(".epic-creator-stage.*"))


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


def test_epic_name_pattern_parity(tmp_path, monkeypatch):
    """The host gate's epic-name rule and compute_dag_metrics.find_epics
    decide the same count — the claim and the tree — on opposite sides of
    the trust boundary, where importing one from the other is not allowed
    (see publish-run-report.py's docstring). They are duplicated on
    purpose; THIS test is the sync hook: if either rule changes, this goes
    red before the two sides can disagree in production. Corpus from the
    #110/#118 era: same-key-extension cousins, sidecars, the summary
    itself, noncanonical digits and branch letters. check_epic_list
    deliberately matches more loosely (it flags candidates) and
    repository_resolution's cleanup globs deliberately include sidecar
    cousins; both are out of parity scope by design."""
    import compute_dag_metrics
    monkeypatch.chdir(tmp_path)
    sid = "RHAISTRAT-9002"
    corpus = [
        (f"{sid}-E001.md", True),
        (f"{sid}-E100.md", True),
        (f"{sid}-BRANCH-A-E001.md", True),
        (f"{sid}-E001-ai-signals.md", False),      # sidecar
        (f"{sid}-decomposition.md", False),          # the summary itself
        (f"{sid}-E12.md", False),                    # not 3 digits
        (f"{sid}-E1234.md", False),                  # more than 3 digits
        (f"{sid}-BRANCH-AB-E001.md", False),         # one branch letter only
        (f"{sid}-E001.ai-signals.md", False),        # suffix tricks
        (f"RHAISTRAT-90021-E001.md", False),         # key extension cousin
        ("RHAISTRAT-9002E001.md", False),            # missing separator
        (f"{sid}-E001.md\n", False),                  # trailing-newline name
        (f"{sid}-BRANCH-A-E001.md", None),          # symlinked entry (below)
        (f"{sid}-E777.md", None),                    # directory (below)
    ]
    special = {f"{sid}-BRANCH-A-E001.md", f"{sid}-E777.md"}
    for name, should_count in corpus:
        epic_dir = tmp_path / "artifacts" / "epic-tasks"
        epic_dir.mkdir(parents=True, exist_ok=True)
        if name in special:
            # Non-regular entries are not epic files on either side of the
            # boundary: a symlinked epic and a directory named like one
            # count nowhere (#85 parity).
            if name.endswith("E777.md"):
                (epic_dir / name).mkdir()
                assert len(compute_dag_metrics.find_epics(sid)) == 0, name
                assert publisher._count_epic_files(str(tmp_path), sid) == 0, name
            else:
                target = epic_dir / "target.md"
                target.write_text("body\n")
                (epic_dir / name).symlink_to(target)
                with pytest.raises(compute_dag_metrics.MetricsError):
                    compute_dag_metrics.find_epics(sid)
                with pytest.raises(publisher.ReportError):
                    publisher._count_epic_files(str(tmp_path), sid)
            if name.endswith("E777.md"):
                (epic_dir / name).rmdir()
            else:
                (epic_dir / name).unlink()
                target.unlink()
            continue
        (epic_dir / name).write_text("body\n")
        assert len(compute_dag_metrics.find_epics(sid)) == (
            1 if should_count else 0), name
        assert publisher._count_epic_files(str(tmp_path), sid) == (
            1 if should_count else 0), name
        (epic_dir / name).unlink()


def test_count_epic_files_fails_closed(tmp_path):
    """A directory that cannot be enumerated is a refusal, not a bypass."""
    with pytest.raises(publisher.ReportError) as e:
        publisher._count_epic_files(tmp_path, "RHAISTRAT-1")
    assert "cannot enumerate artifacts/epic-tasks" in str(e.value)


class TestPublisherMatchesGenerator:
    """publish-run-report.py duplicates build_row(); pin them together."""

    CASES = [
        ({"epic_count": 7}, {"score": 12, "pass": False}),
        ({"epic_count": 7}, {"score": 13, "pass": True}),
        ({"epic_count": 7}, {"score": 0, "pass": False, "error": "timeout"}),
        ({"epic_count": 7}, None),
        ({"parent_strat": SID}, None),
        ({"epic_count": 7}, {"score": 5, "pass": "yes"}),
        (None, {"score": 0, "pass": False, "error": "no summary"}),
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
        _summary(workdir, 7)
        _review(workdir, **review)
        with pytest.raises(grr.ArtifactError):
            grr.build_row(SID)
        with pytest.raises(publisher.ReportError):
            publisher.build_row(str(workdir), SID)

    @pytest.mark.parametrize("review", [{"score": 12, "pass": False},
                                        {"score": 13, "pass": True}])

    def test_orphan_normal_review_is_rejected(self, workdir, review):
        """A passed/failed row with no summary is one the judge rejects."""
        _review(workdir, **review)
        with pytest.raises(grr.ArtifactError, match="no decomposition summary"):
            grr.build_row(SID)
        with pytest.raises(publisher.ReportError,
                           match="no decomposition summary"):
            publisher.build_row(str(workdir), SID)


def _alias_bomb(depth=40):
    """Compact YAML whose aliased value expands exponentially as a tree."""
    lines = ["l0: &l0 [x, x]"]
    for i in range(1, depth):
        lines.append(f"l{i}: &l{i} [*l{i - 1}, *l{i - 1}]")
    return lines


def _merge_bomb(depth=40):
    """Compact YAML whose merge aliases expand exponentially when parsed."""
    lines = ["m0: &m0 {a: 1, b: 2}"]
    for i in range(1, depth):
        lines.append(f"m{i}: &m{i} {{<<: [*m{i - 1}, *m{i - 1}], k{i}: 1}}")
    return lines


def _bounded_publisher_call(workdir, call, prelude="", limit=10,
                            memory=1 << 30):
    """Run a publisher call in a subprocess with a deadline and a memory cap.

    A parser that expands a bomb or backtracks catastrophically would hang or
    exhaust memory; in a subprocess that is a killed or timed-out child
    instead of a wedged test run, and either fails the test.  `prelude` runs
    after the modules are imported (``pub``, ``grr``) and before the call.
    Returns what the call produced: {"result": value} or {"error": exception
    name, "message": text}, plus the child's "stderr".
    """
    script = (
        "import importlib.util, json, sys\n"
        f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "import generate_run_report as grr\n"
        f"spec = importlib.util.spec_from_file_location("
        f"'publish_run_report', {str(PUBLISHER)!r})\n"
        "pub = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(pub)\n"
        f"{prelude}\n"
        "try:\n"
        f"    out = {{'result': {call}}}\n"
        "except Exception as exc:\n"
        "    out = {'error': type(exc).__name__, 'message': str(exc)}\n"
        "print(json.dumps(out))\n")

    def limit_memory():
        import resource
        if sys.platform == "darwin":
            # RLIMIT_AS is unsupported on macOS; the deadline still bounds the child.
            return
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", script, str(workdir)],
            cwd=workdir, capture_output=True, text=True,
            timeout=limit, preexec_fn=limit_memory)
    except subprocess.TimeoutExpired:
        pytest.fail(f"parsing did not finish within {limit}s")
    assert proc.returncode == 0, proc.stderr[-500:]
    return {**json.loads(proc.stdout), "stderr": proc.stderr}


class TestFrontmatterBacktracking:
    """An unterminated frontmatter block with many blank lines is bounded.

    Each case runs in a subprocess with a deadline, so a regression to
    quadratic or worse matching fails the test instead of hanging the suite.
    """

    LIMIT = 5.0


    def test_unterminated_blank_line_payload_is_linear(self, workdir):
        out = _bounded_publisher_call(
            workdir,
            "pub.FRONTMATTER_RE.match('---\\n' + '\\n' * 200000) is None",
            limit=self.LIMIT)
        assert out == {"result": True, "stderr": out["stderr"]}


    def test_unterminated_payload_in_artifact_is_a_controlled_failure(
            self, workdir):
        _review(workdir, score=12, **{"pass": False})
        (workdir / f"artifacts/epic-tasks/{SID}-decomposition.md").write_text(
            "---\n" + "\n" * 200000)
        out = _bounded_publisher_call(
            workdir, "pub.build_row(sys.argv[1], %r)" % SID,
            limit=self.LIMIT)
        assert out["error"] == "ReportError"


class TestAliasBombs:
    """Host-side parsing must never expand aliases or merge keys.

    The publisher rejects them before construction, so a bomb is refused in
    bounded time on every input path instead of being expanded while parsing.
    The generator's diagnostics (in-sandbox) still name types only.
    """

    LIMIT = 10  # seconds; an expanded depth-40 bomb would not finish
    MEMORY = 1 << 30  # bytes of address space for the parsing subprocess

    def _bomb_md(self, path, field, depth=40):
        body = "\n".join(_alias_bomb(depth) + [f"{field}: *l{depth - 1}"])
        path.write_text(f"---\n{body}\n---\nbody\n")

    def _bounded(self, workdir, call, prelude=""):
        return _bounded_publisher_call(
            workdir, call, prelude, self.LIMIT, self.MEMORY)

    @pytest.mark.parametrize("field", ["error", "score"])

    def test_review_values_are_reported_by_type_only(self, workdir, field):
        _summary(workdir, 7)
        self._bomb_md(workdir / f"artifacts/epic-reviews/{SID}-decomp-review.md",
                      field)
        pub = self._bounded(workdir, "pub.build_row(sys.argv[1], %r)" % SID)
        with pytest.raises(grr.ArtifactError) as gen:
            grr.build_row(SID)
        assert pub["error"] == "ReportError"
        assert "unparseable" in pub["message"]
        assert len(pub["message"]) < 300
        assert "list" in str(gen.value)
        assert len(str(gen.value)) < 300


    def test_epic_count_alias_is_rejected_at_parse_time(self, workdir):
        self._bomb_md(workdir / f"artifacts/epic-tasks/{SID}-decomposition.md",
                      "epic_count")
        pub = self._bounded(workdir, "pub.build_row(sys.argv[1], %r)" % SID)
        with pytest.raises(grr.ArtifactError) as gen:
            grr.build_row(SID)
        assert pub["error"] == "ReportError"
        assert "unparseable" in pub["message"]
        assert len(pub["message"]) < 300
        assert "list" in str(gen.value)
        assert len(str(gen.value)) < 300


    def test_pipeline_state_alias_is_rejected_at_parse_time(self, workdir):
        body = "\n".join(_alias_bomb() + ["phase: *l39", "start_time: x"])
        (workdir / "tmp/pipeline-state.yaml").write_text(body + "\n")
        out = self._bounded(workdir, "pub.load_inputs(sys.argv[1])")
        assert out["error"] == "ReportError"
        assert "not parseable" in out["message"]


    def test_merge_bomb_in_frontmatter_is_rejected(self, workdir):
        _summary(workdir, 7)
        body = "\n".join(_merge_bomb() + ["<<: *m39"])
        (workdir / f"artifacts/epic-reviews/{SID}-decomp-review.md").write_text(
            f"---\n{body}\n---\nbody\n")
        out = self._bounded(workdir, "pub.build_row(sys.argv[1], %r)" % SID)
        assert out["error"] == "ReportError"
        assert "unparseable" in out["message"]


    def test_merge_bomb_in_pipeline_state_is_rejected(self, workdir):
        body = "\n".join(_merge_bomb() + ["<<: *m39", "phase: DONE"])
        (workdir / "tmp/pipeline-state.yaml").write_text(body + "\n")
        out = self._bounded(workdir, "pub.load_inputs(sys.argv[1])")
        assert out["error"] == "ReportError"
        assert "not parseable" in out["message"]

    @pytest.mark.parametrize("text", [
        "a: &x [1]\nb: *x\n",
        "<<: {a: 1}\nb: 2\n",
    ])

    def test_aliases_and_merge_keys_are_refused_even_when_small(self, text):
        with pytest.raises(yaml.YAMLError):
            publisher.safe_load(text)


    def test_plain_yaml_still_loads(self):
        assert publisher.safe_load("a: 1\nb: [x, y]\n") == {
            "a": 1, "b": ["x", "y"]}


    def test_deeply_nested_yaml_is_a_yaml_error(self):
        with pytest.raises(yaml.YAMLError):
            publisher.safe_load("[" * 100000)

    # Records every yaml entry point the child uses.  Plain safe_load is
    # refused outright: a MemoryError from expanding a bomb would be swallowed
    # by main()'s best-effort cleanup, so the loader used must be asserted too.
    SPY_YAML = (
        "import yaml\n"
        "loaders = []\n"
        "_load = yaml.load\n"
        "def _spy(text, Loader=None):\n"
        "    loaders.append(getattr(Loader, '__name__', str(Loader)))\n"
        "    return _load(text, Loader=Loader)\n"
        "def _no_safe_load(*args, **kwargs):\n"
        "    loaders.append('yaml.safe_load')\n"
        "    raise RuntimeError('yaml.safe_load must not be used')\n"
        "yaml.load = _spy\n"
        "yaml.safe_load = _no_safe_load\n")

    @pytest.mark.parametrize("bomb,tail", [
        (_alias_bomb, ["start_time: *l39", "phase: DONE"]),
        (_merge_bomb, ["<<: *m39", "start_time: x", "phase: DONE"]),
    ])

    def test_cleanup_path_does_not_expand_a_state_bomb(
            self, workdir, bomb, tail):
        """main()'s failure cleanup re-parses the state; it must stay bounded.

        Merge expansion is what makes plain safe_load blow up, so the merge
        case is the one that would catch a cleanup reverted to safe_load.
        """
        (workdir / "tmp/pipeline-state.yaml").write_text(
            "\n".join(bomb() + tail) + "\n")
        out = self._bounded(
            workdir, "[pub.main(['publish', sys.argv[1]]), loaders]",
            prelude=self.SPY_YAML)
        assert out["result"][0] == 1
        assert "FAIL" in out["stderr"]
        # once for the failed publish, once for the cleanup re-parse
        assert out["result"][1] == ["_NoAliasLoader"] * 2


    def test_check_report_diagnostics_do_not_repr_containers(self, workdir):
        """The standalone checker names container values by type only."""
        _summary(workdir, 7)
        text = ("results:\n- strat_id: " + SID + "\n  epic_count: [1, 2]\n"
                "  status: decomposed\ntotal: 1\n")
        report = workdir / REPORT
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text)
        out = self._bounded(
            workdir, f"grr.check_report({REPORT!r}, [{SID!r}])")
        problems = out["result"]
        assert problems
        assert all(len(p) < 300 for p in problems)
        assert any("<list>" in p for p in problems)


    def test_long_string_error_is_still_copied(self, workdir):
        _summary(workdir, 7)
        _review(workdir, error="timeout " * 50, score=0, **{"pass": False})
        row = publisher.build_row(str(workdir), SID)
        assert row == grr.build_row(SID)
        assert row["error"] == "timeout " * 50


class TestGeneratorHardening:

    def test_remove_report_refuses_symlinked_parent(self, workdir, capsys):
        outside = workdir / "outside"
        outside.mkdir()
        shutil.rmtree(workdir / "artifacts")
        (workdir / "artifacts").symlink_to(outside)
        (outside / "decompose-runs").mkdir()
        victim = outside / "decompose-runs" / Path(REPORT).name
        victim.write_text("keep me\n")
        grr._remove_report(REPORT)
        assert victim.read_text() == "keep me\n"
        assert "symlink" in capsys.readouterr().err


    def test_remove_report_still_removes_regular_report(self, workdir):
        path = workdir / REPORT
        path.parent.mkdir(parents=True)
        path.write_text("stale\n")
        grr._remove_report(REPORT)
        assert not path.exists()

    @pytest.mark.parametrize("content", [b"\xff\xfe\x00bad", b"{{: ["])

    def test_check_reports_undecodable_report_as_problem(self, workdir,
                                                         content):
        path = workdir / REPORT
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        problems = grr.check_report(REPORT, [SID])
        assert len(problems) == 1


    def test_check_reports_unreadable_report_as_problem(self, workdir,
                                                        monkeypatch):
        path = workdir / REPORT
        path.parent.mkdir(parents=True)
        path.write_text("results: []\n")

        def boom(*args, **kwargs):
            raise PermissionError("denied")
        monkeypatch.setattr("builtins.open", boom)
        problems = grr.check_report(REPORT, [SID])
        assert problems == [f"report {REPORT} is unreadable (PermissionError)"]


class TestCheckReportBombs:
    """The --check and REPORT->DONE path must not expand a bombed report.

    check_report parses the agent-writable report in-sandbox with the
    alias-rejecting loader, so a bomb is refused in bounded time instead of
    being expanded while parsing.
    """

    LIMIT = 10  # seconds; an expanded depth-40 bomb would not finish
    MEMORY = 1 << 30  # bytes of address space for the parsing subprocess

    @pytest.mark.parametrize("lines", [
        _alias_bomb() + ["total: *l39"],
        _merge_bomb() + ["total: 1"],
    ], ids=["alias-bomb", "merge-bomb"])

    def test_bombed_report_is_refused_in_bounded_time(self, workdir, lines):
        _summary(workdir, 7)
        path = workdir / REPORT
        path.parent.mkdir(parents=True)
        path.write_text("\n".join(lines) + "\n")
        out = _bounded_publisher_call(
            workdir, "grr.check_report(%r, [%r])" % (REPORT, SID),
            limit=self.LIMIT, memory=self.MEMORY)
        problems = out["result"]
        assert len(problems) == 1
        assert "not parseable YAML" in problems[0]


class TestZeroStrategyRun:
    """An existing but empty IDs file is a valid zero-strategy run."""

    def _state(self, workdir):
        (workdir / "tmp/pipeline-state.yaml").write_text(yaml.dump({
            "phase": "DONE", "batch_size": 25, "start_time": START}))


    def test_generator_empty_ids_file_writes_empty_report(
            self, workdir, monkeypatch):
        (workdir / "tmp/pipeline-all-ids.txt").write_text("")
        _run(monkeypatch)
        report = yaml.safe_load((workdir / REPORT).read_text())
        assert report["started"] == START
        assert report["total"] == 0
        assert report["results"] == []


    def test_generator_missing_ids_file_still_fails(
            self, workdir, monkeypatch, capsys):
        (workdir / "tmp/pipeline-all-ids.txt").unlink()
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch)
        assert exc.value.code == 1
        assert "No IDs to report on" in capsys.readouterr().err
        assert not (workdir / REPORT).exists()


    def test_publisher_empty_ids_file_writes_empty_report(self, workdir):
        self._state(workdir)
        (workdir / "tmp/pipeline-all-ids.txt").write_text("")
        result = subprocess.run(
            [sys.executable, str(PUBLISHER), str(workdir)],
            capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        report = yaml.safe_load((workdir / REPORT).read_text())
        assert report["total"] == 0
        assert report["results"] == []


    def test_publisher_missing_ids_file_still_fails(self, workdir):
        self._state(workdir)
        (workdir / "tmp/pipeline-all-ids.txt").unlink()
        result = subprocess.run(
            [sys.executable, str(PUBLISHER), str(workdir)],
            capture_output=True, text=True, timeout=60)
        assert result.returncode == 1
        assert "tmp/pipeline-all-ids.txt is missing" in result.stderr
        assert not (workdir / REPORT).exists()

    def _init(self, workdir):
        # init imports the repository-resolution helpers from the skill.
        shutil.copytree(ROOT / "skills/repository-resolution",
                        workdir / "skills/repository-resolution",
                        ignore=shutil.ignore_patterns("__pycache__"))
        return _pipeline(workdir, "init")


    def test_init_discards_stale_retry_list(self, pipeline_dir):
        """A retry list from a previous run must not survive init: a fresh
        collection treats an existing one as an interrupted collection and
        would trust a stale set (#85)."""
        ids = pipeline_dir / "tmp/pipeline-retry-ids.txt"
        ids.write_text("RHAISTRAT-9002\n")
        tmp_file = pipeline_dir / "tmp/pipeline-retry-ids.txt.tmp"
        tmp_file.write_text("RHAISTRAT-9003\n")
        result = self._init(pipeline_dir)
        assert result.returncode == 0, result.stderr
        assert not ids.exists()
        assert not tmp_file.exists()


    def test_init_discards_stale_empty_ids_file(self, pipeline_dir):
        """A stale empty ids file must not satisfy REPORT before discovery."""
        ids = pipeline_dir / "tmp/pipeline-all-ids.txt"
        ids.write_text("")
        result = self._init(pipeline_dir)
        assert result.returncode == 0, result.stderr
        assert not ids.exists()
        result = _pipeline(pipeline_dir, "set-phase", "REPORT")
        assert result.returncode == 1
        assert "zero-strategy" in result.stderr
        assert _pipeline(pipeline_dir, "get-phase").stdout.strip() == "INIT"
        assert not (pipeline_dir / "artifacts/decompose-runs").exists() or \
            not list((pipeline_dir / "artifacts/decompose-runs").glob("*"))

    def test_empty_ids_file_written_after_init_is_accepted(
            self, pipeline_dir):
        result = self._init(pipeline_dir)
        assert result.returncode == 0, result.stderr
        (pipeline_dir / "tmp/pipeline-all-ids.txt").write_text("")
        assert _pipeline(pipeline_dir, "set-phase", "REPORT").returncode == 0
        result = _pipeline(pipeline_dir, "run-phase")
        assert result.returncode == 0, result.stderr
        report = list(
            (pipeline_dir / "artifacts/decompose-runs").glob("*.yaml"))
        assert len(report) == 1
        assert yaml.safe_load(report[0].read_text())["total"] == 0


    def test_post_script_publishes_empty_report(self, pipeline_dir, tmp_path):
        (pipeline_dir / "tmp/pipeline-all-ids.txt").write_text("")
        assert _pipeline(pipeline_dir, "run-phase").returncode == 0
        assert _pipeline(pipeline_dir, "next-action").returncode == 0
        assert _pipeline(pipeline_dir, "get-phase").stdout.strip() == "DONE"
        target, result = _publish_with_post_script(tmp_path, pipeline_dir)
        assert result.returncode == 0, result.stderr
        report = yaml.safe_load((target / REPORT).read_text())
        assert report["total"] == 0
        assert report["results"] == []


def test_publish_gate_refuses_pass_true_without_count(tmp_path):
    """A pass:true review with epic files on disk and no verifiable
    epic_count must not reach Jira uncounted (#85)."""
    epic_dir = tmp_path / "artifacts" / "epic-tasks"
    rev_dir = tmp_path / "artifacts" / "epic-reviews"
    epic_dir.mkdir(parents=True)
    rev_dir.mkdir(parents=True)
    (epic_dir / "RHAISTRAT-1-E001.md").write_text("body\n")
    _write_md(rev_dir / "RHAISTRAT-1-decomp-review.md",
              {"strat_id": "RHAISTRAT-1", "score": 14, "pass": True,
               "error": "launch cap: REVISE_DECOMP"})

    row = {"strat_id": "RHAISTRAT-1", "status": "error"}
    with pytest.raises(publisher.ReportError):
        publisher.check_published_epic_files(str(tmp_path), [row])


def test_publish_gate_exempts_non_passing_error_row(tmp_path):
    """A recorded failure that submit.py will never act on stays exempt
    even with an unverifiable count (#85)."""
    epic_dir = tmp_path / "artifacts" / "epic-tasks"
    rev_dir = tmp_path / "artifacts" / "epic-reviews"
    epic_dir.mkdir(parents=True)
    rev_dir.mkdir(parents=True)
    (epic_dir / "RHAISTRAT-1-E001.md").write_text("body\n")
    _write_md(rev_dir / "RHAISTRAT-1-decomp-review.md",
              {"strat_id": "RHAISTRAT-1", "score": 0, "pass": False,
               "error": "launch cap: REVISE_DECOMP"})

    row = {"strat_id": "RHAISTRAT-1", "status": "error"}
    publisher.check_published_epic_files(str(tmp_path), [row])  # no raise
