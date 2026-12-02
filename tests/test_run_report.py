#!/usr/bin/env python3
"""Tests for scripts/generate_run_report.py — report agrees with artifacts."""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import generate_run_report as grr
import pipeline_state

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
