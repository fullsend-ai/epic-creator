#!/usr/bin/env python3
"""Tests for scripts/compute_ai_scores.py — Implementation sum + Investigation routing."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from artifact_utils import read_frontmatter, write_frontmatter
from compute_ai_scores import classify, classify_investigation, compute_for_epic


@pytest.fixture
def tmp_dir(tmp_path):
    orig = os.getcwd()
    os.chdir(tmp_path)
    yield tmp_path
    os.chdir(orig)


def _inv(spec=0, src=0, run=0, cluster=0, human=0):
    return {"question_specificity": spec, "source_accessibility": src,
            "local_runnability": run, "cluster_hardware_dependence": cluster,
            "human_judgment_required": human}


# ── Implementation thresholds (unchanged behavior) ──────────────────────────

class TestImplementationClassify:
    @pytest.mark.parametrize("score,expected", [
        (3, "High"), (5, "High"), (2, "Medium"), (0, "Medium"),
        (-1, "Low"), (-3, "Low"),
    ])
    def test_thresholds(self, score, expected):
        assert classify(score) == expected


# ── Investigation routing model ─────────────────────────────────────────────

class TestInvestigationClassify:
    def test_calibration_against_run_investigations(self):
        # Profiles of four investigations from a real decomposition run, keyed
        # by shape rather than ticket id.
        cases = {
            "sdk-env-var-compliance": (_inv(spec=1, src=1, run=1), "High"),   # was Low under the 9-signal rubric
            "mlflow-otlp-ingestion":  (_inv(spec=1, src=1, run=1), "High"),
            "ui-view-existence":      (_inv(spec=1, src=1, run=0, human=-1), "Medium"),
            "architecture-decision":  (_inv(spec=1, src=0, run=0, human=-2), "Low"),
        }
        for name, (sig, expected) in cases.items():
            _, cls = classify_investigation(sig)
            assert cls == expected, f"{name}: got {cls}, expected {expected}"

    def test_high_requires_no_blockers(self):
        # Strong positives but a cluster blocker caps at Medium, not High.
        _, cls = classify_investigation(_inv(spec=1, src=1, run=1, cluster=-1))
        assert cls == "Medium"

    def test_pure_desk_is_high(self):
        # Readable but not runnable, no blockers -> still High (read OR run).
        _, cls = classify_investigation(_inv(spec=1, src=1, run=0))
        assert cls == "High"

    def test_no_oracle_guard_forces_low(self):
        # Neither readable-with-answer nor runnable -> Low regardless of spec.
        _, cls = classify_investigation(_inv(spec=1, src=0, run=0))
        assert cls == "Low"

    def test_vague_questions_force_low(self):
        _, cls = classify_investigation(_inv(spec=-1, src=1, run=1))
        assert cls == "Low"

    def test_net_negative_is_low(self):
        # Blockers outweigh the positives (total <= -1) -> Low.
        _, cls = classify_investigation(_inv(spec=1, src=1, run=1, cluster=-2, human=-2))
        assert cls == "Low"

    def test_oracle_plus_gating_blocker_is_hybrid(self):
        # A readable oracle exists (the AI can resolve part) but a gating human
        # decision remains -> hybrid/Medium, not Low. Contrast the architecture-
        # decision case, which has NO oracle (src=0) and so routes to a person.
        _, cls = classify_investigation(_inv(spec=1, src=1, run=0, human=-2))
        assert cls == "Medium"


# ── compute_for_epic dispatches on signal set ───────────────────────────────

class TestComputeForEpic:
    def _epic(self, fm):
        write_frontmatter("epic.md", {
            "epic_id": "RHAISTRAT-1-E001", "title": "t",
            "parent_strat": "RHAISTRAT-1", "component": "c", "team": "t",
            "priority": "P0", **fm}, "epic-task")
        compute_for_epic("epic.md")
        data, _ = read_frontmatter("epic.md")
        return data["ai_implementability"], data["ai_implementability_score"]

    def test_investigation_epic_uses_routing_model(self, tmp_dir):
        cls, score = self._epic({"type": "Investigation",
                                  "investigation_signals": _inv(spec=1, src=1, run=1)})
        assert cls == "High" and score == 3

    def test_implementation_epic_uses_signal_sum(self, tmp_dir):
        cls, score = self._epic({"type": "Implementation", "ai_signals": {
            "change_specificity": 1, "pattern_precedent": 1, "adapter_pattern": 0,
            "existing_foundation": 1, "open_questions": -1, "external_dependency": 0,
            "human_process_gates": -1, "repo_access": 1, "architecture_claims": 1}})
        assert cls == "High" and score == 3

    def test_dispatch_is_by_type_not_signal_presence(self, tmp_dir):
        # An Implementation epic carrying a stale investigation_signals block
        # must still be scored by the 9-signal sum, not the routing model.
        cls, score = self._epic({
            "type": "Implementation",
            "ai_signals": {"change_specificity": 1},          # sum = 1 -> Medium
            "investigation_signals": _inv(spec=1, src=1, run=1),  # +3 if mis-dispatched
        })
        assert cls == "Medium" and score == 1


class TestBranchEpicGlob:
    """compute_for_strategy must reach BRANCH-* epics: the 2026-08-19 eval's
    case-007 shipped 7 of 8 conditional epics unscored because the old
    {strat_id}-E*.md glob cannot match {strat_id}-BRANCH-A-E00N.md."""

    EPIC = (
        "---\n"
        "epic_id: {eid}\n"
        "title: T\n"
        "parent_strat: RHAISTRAT-9007\n"
        "component: Dashboard\n"
        "team: t\n"
        "type: Implementation\n"
        "priority: P1\n"
        "ai_signals:\n"
        "  change_specificity: 1\n"
        "---\n\nBody\n"
    )

    def test_branch_files_are_scored(self, tmp_dir):
        from compute_ai_scores import compute_for_strategy
        d = tmp_dir / "artifacts" / "epic-tasks"
        d.mkdir(parents=True)
        for name in ("RHAISTRAT-9007-E001",
                     "RHAISTRAT-9007-BRANCH-A-E002",
                     "RHAISTRAT-9007-BRANCH-B-E002"):
            (d / f"{name}.md").write_text(self.EPIC.format(eid=name))
        assert compute_for_strategy("RHAISTRAT-9007") == 3

    def test_prefix_ids_do_not_cross_match(self, tmp_dir):
        from compute_ai_scores import compute_for_strategy
        d = tmp_dir / "artifacts" / "epic-tasks"
        d.mkdir(parents=True)
        (d / "RHAISTRAT-900-E001.md").write_text(
            self.EPIC.format(eid="RHAISTRAT-900-E001"))
        (d / "RHAISTRAT-9001-E001.md").write_text(
            self.EPIC.format(eid="RHAISTRAT-9001-E001"))
        assert compute_for_strategy("RHAISTRAT-900") == 1


# ── Signal values are validated at consumption (#156) ──────────────────────

class TestSignalValidation:
    """An agent-typed signal outside the schema enum must fail the scoring
    step with the epic, field and value named — not surface ~40 min later at
    judge time (case-021: ai_signals.human_process_gates=-2)."""

    SID = "RHAISTRAT-8001"

    def _write(self, name, typ, block, signals):
        """Write an epic file by hand: the agent can bypass frontmatter.py."""
        d = os.path.join("artifacts", "epic-tasks")
        os.makedirs(d, exist_ok=True)
        lines = [f"epic_id: {name}", "title: T", f"parent_strat: {self.SID}",
                 "component: c", "team: t", f"type: {typ}", "priority: P1",
                 f"{block}:"]
        lines += [f"  {k}: {v}" for k, v in signals.items()]
        path = os.path.join(d, f"{name}.md")
        with open(path, "w") as f:
            f.write("---\n" + "\n".join(lines) + "\n---\n\nBody\n")
        return path

    def _run_main(self, monkeypatch, *ids):
        import compute_ai_scores
        monkeypatch.setattr(sys, "argv", ["compute_ai_scores.py", *ids])
        with pytest.raises(SystemExit) as exc:
            compute_ai_scores.main()
            raise SystemExit(0)
        return exc.value.code

    @pytest.mark.parametrize("value,shown", [
        ("-2", "-2 not in [-1, 0, 1]"),
        ("2", "2 not in [-1, 0, 1]"),
        ("true", "expected int, got bool"),
        ("'1'", "expected int, got str"),
    ])
    def test_out_of_range_ai_signal_fails_and_writes_no_score(
            self, tmp_dir, value, shown):
        from compute_ai_scores import InvalidSignalsError
        path = self._write(f"{self.SID}-E001", "Implementation", "ai_signals",
                           {"change_specificity": 1,
                            "human_process_gates": value})
        with pytest.raises(InvalidSignalsError) as exc:
            compute_for_epic(path)
        assert (f"{self.SID}-E001 ai_signals.human_process_gates: {shown}"
                in str(exc.value))
        data, _ = read_frontmatter(path)
        assert "ai_implementability_score" not in data
        assert "ai_implementability" not in data

    def test_missing_or_null_signal_defaults_to_zero(self, tmp_dir):
        path = self._write(f"{self.SID}-E001", "Implementation", "ai_signals",
                           {"change_specificity": 1, "open_questions": "null"})
        assert compute_for_epic(path)[1:3] == (1, "Medium")

    def test_out_of_enum_investigation_signal_fails(self, tmp_dir):
        from compute_ai_scores import InvalidSignalsError
        path = self._write(f"{self.SID}-E001", "Investigation",
                           "investigation_signals",
                           {"question_specificity": 1,
                            "source_accessibility": -1})
        with pytest.raises(InvalidSignalsError) as exc:
            compute_for_epic(path)
        assert (f"{self.SID}-E001 investigation_signals.source_accessibility:"
                " -1 not in [0, 1]" in str(exc.value))

    def test_main_exits_nonzero_naming_epic_field_value(
            self, tmp_dir, monkeypatch, capsys):
        # One bad BRANCH epic fails its whole strategy (no epic of it is
        # scored); a separate valid strategy is still scored.
        good = self._write(f"{self.SID}-E001", "Implementation", "ai_signals",
                           {"change_specificity": 1})
        self._write(f"{self.SID}-BRANCH-A-E002", "Implementation",
                    "ai_signals", {"human_process_gates": -2})
        other = self._write("RHAISTRAT-8002-E001", "Implementation",
                            "ai_signals", {"change_specificity": 1})
        assert self._run_main(monkeypatch, self.SID, "RHAISTRAT-8002") == 1
        err = capsys.readouterr().err
        assert (f"ERROR: {self.SID}-BRANCH-A-E002 ai_signals."
                "human_process_gates: -2 not in [-1, 0, 1]" in err)
        assert f"invalid signal values in 1 strategies: {self.SID}" in err
        assert "ai_implementability_score" not in read_frontmatter(good)[0]
        assert read_frontmatter(other)[0]["ai_implementability_score"] == 1

    def test_main_exits_zero_when_all_valid(self, tmp_dir, monkeypatch):
        self._write(f"{self.SID}-E001", "Implementation", "ai_signals",
                    {"change_specificity": 1, "human_process_gates": -1})
        assert self._run_main(monkeypatch, self.SID) == 0

    def test_frontmatter_write_path_rejects_out_of_range(self, tmp_dir):
        from artifact_utils import ValidationError
        with pytest.raises(ValidationError,
                           match=r"ai_signals\.human_process_gates: -2 not in"):
            write_frontmatter("epic.md", {
                "epic_id": f"{self.SID}-E001", "title": "t",
                "parent_strat": self.SID, "component": "c", "team": "t",
                "type": "Implementation", "priority": "P0",
                "ai_signals": {"human_process_gates": -2}}, "epic-task")


class TestPipelineFailsInvalidSignals:
    """The DECOMPOSE / revise transitions must not advance a strategy whose
    scoring failed on an out-of-range signal: it is dropped from the wave and
    its artifacts removed, so BATCH_DONE routes it to the retry cycle."""

    REPO = os.path.join(os.path.dirname(__file__), "..")

    def _setup(self, tmp_dir, ids_file):
        import yaml
        # _compute_ai_scores shells out to scripts/ relative to the cwd.
        (tmp_dir / "scripts").symlink_to(
            os.path.abspath(os.path.join(self.REPO, "scripts")))
        (tmp_dir / "tmp").mkdir()
        epics = tmp_dir / "artifacts" / "epic-tasks"
        reviews = tmp_dir / "artifacts" / "epic-reviews"
        epics.mkdir(parents=True)
        reviews.mkdir(parents=True)
        for sid, value in (("RHAISTRAT-8001", -2), ("RHAISTRAT-8002", 1)):
            fm = {"epic_id": f"{sid}-E001", "title": "T",
                  "parent_strat": sid, "component": "c", "team": "t",
                  "type": "Implementation", "priority": "P1",
                  "ai_signals": {"human_process_gates": value}}
            (epics / f"{sid}-E001.md").write_text(
                "---\n" + yaml.dump(fm) + "---\nbody\n")
            (epics / f"{sid}-E001-ai-signals.md").write_text("# Signals\n")
            (epics / f"{sid}-decomposition.md").write_text(
                "---\nparent_strat: " + sid + "\n---\nbody\n")
            (reviews / f"{sid}-decomp-review.md").write_text(
                "---\nstrat_id: " + sid + "\n---\nbody\n")
        (tmp_dir / ids_file).write_text("RHAISTRAT-8001\nRHAISTRAT-8002\n")
        return epics, reviews

    @pytest.mark.parametrize("phase,ids_file", [
        ("DECOMPOSE", "tmp/pipeline-active-ids.txt"),
        ("REVISE_DECOMP", "tmp/pipeline-revise-ids.txt"),
        ("RE_REVISE", "tmp/pipeline-revise-ids.txt"),
    ])
    def test_invalid_strategy_is_failed_for_retry(
            self, tmp_dir, monkeypatch, capsys, phase, ids_file):
        import pipeline_state
        epics, reviews = self._setup(tmp_dir, ids_file)
        monkeypatch.setattr(pipeline_state, "_compute_dag_metrics",
                            lambda f: None)
        pipeline_state.advance({"phase": phase})

        assert (tmp_dir / ids_file).read_text().split() == ["RHAISTRAT-8002"]
        for name in ("RHAISTRAT-8001-E001.md", "RHAISTRAT-8001-E001-ai-signals.md",
                     "RHAISTRAT-8001-decomposition.md"):
            assert not (epics / name).exists()
        assert not (reviews / "RHAISTRAT-8001-decomp-review.md").exists()
        assert (epics / "RHAISTRAT-8002-decomposition.md").exists()
        data, _ = read_frontmatter(str(epics / "RHAISTRAT-8002-E001.md"))
        assert data["ai_implementability_score"] == 1
        err = capsys.readouterr().err
        assert ("RHAISTRAT-8001-E001 ai_signals.human_process_gates: "
                "-2 not in [-1, 0, 1]" in err)
        assert "failing RHAISTRAT-8001 for the retry cycle" in err


class TestMixedWave:
    """One malformed epic must not stall the transition or hide an invalid
    strategy next to it: the malformed one is warned about and kept, the
    out-of-range one is dropped for retry, the valid one is scored."""

    REPO = TestPipelineFailsInvalidSignals.REPO

    def _epic(self, epics, sid, signals_yaml):
        (epics / f"{sid}-E001.md").write_text(
            f"---\nepic_id: {sid}-E001\ntitle: T\nparent_strat: {sid}\n"
            "component: c\nteam: t\ntype: Implementation\npriority: P1\n"
            f"ai_signals:\n{signals_yaml}\n---\nbody\n")
        (epics / f"{sid}-decomposition.md").write_text(
            f"---\nparent_strat: {sid}\n---\nbody\n")

    def _setup(self, tmp_dir):
        (tmp_dir / "scripts").symlink_to(
            os.path.abspath(os.path.join(self.REPO, "scripts")))
        (tmp_dir / "tmp").mkdir()
        epics = tmp_dir / "artifacts" / "epic-tasks"
        epics.mkdir(parents=True)
        (tmp_dir / "artifacts" / "epic-reviews").mkdir()
        # Unclosed flow mapping: yaml.safe_load raises.
        self._epic(epics, "RHAISTRAT-8001", "  change_specificity: {1")
        self._epic(epics, "RHAISTRAT-8002", "  human_process_gates: -2")
        self._epic(epics, "RHAISTRAT-8003", "  change_specificity: 1")
        (tmp_dir / "tmp" / "pipeline-active-ids.txt").write_text(
            "RHAISTRAT-8001\nRHAISTRAT-8002\nRHAISTRAT-8003\n")
        return epics

    def test_malformed_epic_is_warned_and_does_not_stall(
            self, tmp_dir, monkeypatch, capsys):
        import pipeline_state
        epics = self._setup(tmp_dir)
        monkeypatch.setattr(pipeline_state, "_compute_dag_metrics",
                            lambda f: None)
        pipeline_state.advance({"phase": "DECOMPOSE"})

        # Malformed strategy stays (review catches it); invalid one is dropped.
        assert (tmp_dir / "tmp/pipeline-active-ids.txt").read_text().split() \
            == ["RHAISTRAT-8001", "RHAISTRAT-8003"]
        assert (epics / "RHAISTRAT-8001-E001.md").exists()
        assert not (epics / "RHAISTRAT-8002-E001.md").exists()
        assert not (epics / "RHAISTRAT-8002-decomposition.md").exists()
        # The valid strategy listed after the malformed one is still scored.
        data, _ = read_frontmatter(str(epics / "RHAISTRAT-8003-E001.md"))
        assert data["ai_implementability_score"] == 1
        err = capsys.readouterr().err
        assert "WARNING: RHAISTRAT-8001: epic frontmatter unreadable" in err
        assert "failing RHAISTRAT-8002 for the retry cycle" in err
        assert "failing RHAISTRAT-8001" not in err


class TestUnreadableEpicDoesNotMaskInvalidSignals:
    """Malformed E001 plus out-of-range E002 in the same strategy: the
    strategy is still failed for the retry cycle."""

    REPO = TestPipelineFailsInvalidSignals.REPO
    SID = "RHAISTRAT-8001"

    def _setup(self, tmp_dir):
        (tmp_dir / "scripts").symlink_to(
            os.path.abspath(os.path.join(self.REPO, "scripts")))
        (tmp_dir / "tmp").mkdir()
        epics = tmp_dir / "artifacts" / "epic-tasks"
        epics.mkdir(parents=True)
        (tmp_dir / "artifacts" / "epic-reviews").mkdir()
        sid = self.SID
        # Unclosed flow mapping: yaml.safe_load raises.
        (epics / f"{sid}-E001.md").write_text(
            f"---\nepic_id: {sid}-E001\nai_signals:\n"
            "  change_specificity: {1\n---\nbody\n")
        (epics / f"{sid}-E002.md").write_text(
            f"---\nepic_id: {sid}-E002\ntitle: T\nparent_strat: {sid}\n"
            "component: c\nteam: t\ntype: Implementation\npriority: P1\n"
            "ai_signals:\n  human_process_gates: -2\n---\nbody\n")
        (epics / f"{sid}-decomposition.md").write_text(
            f"---\nparent_strat: {sid}\n---\nbody\n")
        (tmp_dir / "tmp" / "pipeline-active-ids.txt").write_text(sid + "\n")
        return epics

    def test_scan_reports_both(self, tmp_dir):
        from compute_ai_scores import scan_strategy_signals
        self._setup(tmp_dir)
        errors, unreadable = scan_strategy_signals(self.SID)
        assert errors == [f"{self.SID}-E002 ai_signals.human_process_gates: "
                          "-2 not in [-1, 0, 1]"]
        assert [os.path.basename(p) for p, _ in unreadable] == \
            [f"{self.SID}-E001.md"]

    def test_strategy_with_unreadable_and_invalid_epics_is_dropped(
            self, tmp_dir, monkeypatch, capsys):
        import pipeline_state
        epics = self._setup(tmp_dir)
        monkeypatch.setattr(pipeline_state, "_compute_dag_metrics",
                            lambda f: None)
        pipeline_state.advance({"phase": "DECOMPOSE"})

        assert (tmp_dir / "tmp/pipeline-active-ids.txt").read_text().split() \
            == []
        assert not (epics / f"{self.SID}-E002.md").exists()
        assert not (epics / f"{self.SID}-decomposition.md").exists()
        err = capsys.readouterr().err
        assert f"WARNING: {self.SID}: epic frontmatter unreadable" in err
        assert f"failing {self.SID} for the retry cycle" in err


class TestDropStrategiesFailedRemoval:
    def test_unremovable_artifact_keeps_id_in_wave(
            self, tmp_dir, monkeypatch, capsys):
        import pipeline_state
        epics = tmp_dir / "artifacts" / "epic-tasks"
        epics.mkdir(parents=True)
        (tmp_dir / "tmp").mkdir()
        for sid in ("RHAISTRAT-8001", "RHAISTRAT-8002"):
            (epics / f"{sid}-decomposition.md").write_text("x")
        ids = "tmp/pipeline-active-ids.txt"
        (tmp_dir / ids).write_text("RHAISTRAT-8001\nRHAISTRAT-8002\n")

        real_remove = os.remove

        def flaky(path):
            if path.endswith("RHAISTRAT-8001-decomposition.md"):
                raise PermissionError("denied")
            real_remove(path)
        monkeypatch.setattr(os, "remove", flaky)
        with pytest.raises(SystemExit) as excinfo:
            pipeline_state._drop_strategies(
                ids, ["RHAISTRAT-8001", "RHAISTRAT-8002"], "test")

        # The transition fails; it never advances with a rejected ID active.
        assert excinfo.value.code == 1
        assert (tmp_dir / ids).read_text().split() == ["RHAISTRAT-8001"]
        assert (epics / "RHAISTRAT-8001-decomposition.md").exists()
        assert not (epics / "RHAISTRAT-8002-decomposition.md").exists()
        err = capsys.readouterr().err
        assert "keeping RHAISTRAT-8001 in the wave" in err
        assert "cannot advance with rejected strategies" in err

    def test_phase_does_not_advance_when_removal_fails(
            self, tmp_dir, monkeypatch):
        import pipeline_state
        (tmp_dir / "scripts").symlink_to(os.path.abspath(
            os.path.join(TestPipelineFailsInvalidSignals.REPO, "scripts")))
        (tmp_dir / "tmp").mkdir()
        epics = tmp_dir / "artifacts" / "epic-tasks"
        epics.mkdir(parents=True)
        (tmp_dir / "artifacts" / "epic-reviews").mkdir()
        sid = "RHAISTRAT-8001"
        (epics / f"{sid}-E001.md").write_text(
            f"---\nepic_id: {sid}-E001\ntitle: T\nparent_strat: {sid}\n"
            "component: c\nteam: t\ntype: Implementation\npriority: P1\n"
            "ai_signals:\n  human_process_gates: -2\n---\nbody\n")
        (epics / f"{sid}-decomposition.md").write_text("x")
        (tmp_dir / "tmp" / "pipeline-active-ids.txt").write_text(sid + "\n")
        monkeypatch.setattr(pipeline_state, "_compute_dag_metrics",
                            lambda f: None)

        real_remove = os.remove

        def flaky(path):
            if path.endswith(f"{sid}-decomposition.md"):
                raise PermissionError("denied")
            real_remove(path)
        monkeypatch.setattr(os, "remove", flaky)

        with pytest.raises(SystemExit) as excinfo:
            pipeline_state.advance({"phase": "DECOMPOSE"})
        assert excinfo.value.code == 1


class TestDropToRetryToDone:
    """End to end: an out-of-range signal drops the strategy at DECOMPOSE,
    BATCH_DONE routes it to ERROR_COLLECT, the retry re-decomposes it, and the
    pipeline reaches DONE."""

    REPO = TestPipelineFailsInvalidSignals.REPO
    SID = "RHAISTRAT-8001"

    def _epic(self, epics, value):
        import yaml
        fm = {"epic_id": f"{self.SID}-E001", "title": "T",
              "parent_strat": self.SID, "component": "c", "team": "t",
              "type": "Implementation", "priority": "P1",
              "ai_signals": {"human_process_gates": value}}
        (epics / f"{self.SID}-E001.md").write_text(
            "---\n" + yaml.dump(fm) + "---\nbody\n")
        (epics / f"{self.SID}-decomposition.md").write_text(
            f"---\nparent_strat: {self.SID}\n---\nbody\n")

    def test_drop_then_error_collect_then_done(
            self, tmp_dir, monkeypatch, capsys):
        import subprocess
        import yaml
        import pipeline_state
        (tmp_dir / "scripts").symlink_to(
            os.path.abspath(os.path.join(self.REPO, "scripts")))
        (tmp_dir / "tmp").mkdir()
        epics = tmp_dir / "artifacts" / "epic-tasks"
        epics.mkdir(parents=True)
        (tmp_dir / "artifacts" / "epic-reviews").mkdir()
        monkeypatch.setattr(pipeline_state, "_compute_dag_metrics",
                            lambda f: None)
        monkeypatch.setattr(pipeline_state, "_verify_run_report",
                            lambda state: None)
        for name in ("pipeline-active-ids.txt", "pipeline-all-ids.txt"):
            (tmp_dir / "tmp" / name).write_text(f"{self.SID}\n")
        state = {"phase": "DECOMPOSE", "batch": 1, "total_batches": 1,
                 "retry_cycle": 0}
        (tmp_dir / "tmp" / "pipeline-state.yaml").write_text(yaml.dump(state))

        # 1. First attempt carries an out-of-range value: dropped.
        self._epic(epics, -2)
        pipeline_state.advance(state)
        assert (tmp_dir / "tmp/pipeline-active-ids.txt").read_text() == ""
        assert not (epics / f"{self.SID}-decomposition.md").exists()

        # 2. BATCH_DONE sees no decomposition and routes to ERROR_COLLECT.
        state["phase"] = "BATCH_DONE"
        nxt, summary = pipeline_state.advance(state)
        assert nxt == "ERROR_COLLECT" and "errors=1" in summary

        # 3. error_collect.py sets up the retry batch.
        subprocess.run([sys.executable, "scripts/error_collect.py"],
                       check=True, capture_output=True, text=True)
        assert (tmp_dir / "tmp/pipeline-retry-ids.txt").read_text().split() \
            == [self.SID]
        state = yaml.safe_load((tmp_dir / "tmp/pipeline-state.yaml").read_text())
        assert state["retry_cycle"] == 1
        state["phase"] = "ERROR_COLLECT"
        assert pipeline_state.advance(state)[0] == "BATCH_START"

        # 4. The retry batch (BATCH_START sets batch=1) produces valid
        # signals and is scored.
        state["batch"] = 1
        (tmp_dir / "tmp/pipeline-active-ids.txt").write_text(f"{self.SID}\n")
        self._epic(epics, 1)
        state["phase"] = "DECOMPOSE"
        pipeline_state.advance(state)
        assert (tmp_dir / "tmp/pipeline-active-ids.txt").read_text().split() \
            == [self.SID]
        data, _ = read_frontmatter(str(epics / f"{self.SID}-E001.md"))
        assert data["ai_implementability_score"] == 1

        # 5. Retry cycle is spent: BATCH_DONE -> REPORT -> DONE.
        state["phase"] = "BATCH_DONE"
        assert pipeline_state.advance(state)[0] == "REPORT"
        state["phase"] = "REPORT"
        assert pipeline_state.advance(state)[0] == "DONE"
