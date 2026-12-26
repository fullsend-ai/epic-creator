#!/usr/bin/env python3
"""Tests for scripts/pipeline_state.py review/revise transitions.

Covers the first-revise skip on a clean review pass, re-review selection after
revision (including one re-review of an unchanged failure per batch), and
per-batch resets.
"""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from artifact_utils import read_frontmatter
import pipeline_state
from pipeline_state import PHASE_CONFIG, advance


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Score computation shells out to scripts/ relative to cwd; not under test.
    monkeypatch.setattr(pipeline_state, "_compute_ai_scores", lambda *_: None)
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


class TestReReviewAfterUnchangedRevision:
    """AISDLC-172: revision made no edits, but the review still says pass: false."""

    REVIEW = "artifacts/epic-reviews/{}-decomp-review.md"
    DECOMP = "artifacts/epic-tasks/{}-decomposition.md"

    def _revise(self, workdir, reviews, revised):
        """Run REVIEW_DECOMP, then fake the revise agent setting ``revised``.

        ``revised`` is a bool for every ID, or a {strat_id: bool} dict.
        """
        _setup(workdir, reviews)
        advance({"phase": "REVIEW_DECOMP"})
        for strat_id in reviews:
            flag = revised[strat_id] if isinstance(revised, dict) else revised
            _write_md(workdir / self.DECOMP.format(strat_id),
                      {"parent_strat": strat_id, "epic_count": 2,
                       "critical_path_length": 2, "revised": flag})

    def _run_loop(self, workdir, state, re_review_result):
        """Drive RE_REVIEW_CHECK onward for RHAISTRAT-1, faking agents.

        Each re-review writes ``re_review_result``; each revise makes no edits.
        Returns (re-review count, re-revise count).
        """
        review = workdir / self.REVIEW.format("RHAISTRAT-1")
        decomp = workdir / self.DECOMP.format("RHAISTRAT-1")
        re_reviews = re_revises = 0
        for _ in range(20):
            nxt, _ = advance(state)
            if nxt == "RE_REVIEW":
                re_reviews += 1
                assert not review.exists()  # poller must wait for a fresh one
                _write_md(review, {"strat_id": "RHAISTRAT-1", **re_review_result})
            elif nxt == "RE_REVISE":
                re_revises += 1
                # REVISE_CHECK must clear the sentinel so the poller waits.
                assert _revised_flag(workdir, "RHAISTRAT-1") == "absent"
                _write_md(decomp, {"parent_strat": "RHAISTRAT-1", "epic_count": 2,
                                   "critical_path_length": 2, "revised": False})
            state["phase"] = nxt
            if nxt == "BATCH_DONE":
                return re_reviews, re_revises
        raise AssertionError("revise loop did not terminate")

    def test_failed_review_is_re_reviewed_without_edits(self, workdir):
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 0}
        nxt, _ = advance(state)
        assert nxt == "RE_REVIEW"
        assert _revise_ids(workdir) == ["RHAISTRAT-1"]
        assert state["no_edit_re_reviewed"] == ["RHAISTRAT-1"]
        # Stale pass: false is removed so the poller waits for a fresh review.
        assert not (workdir / self.REVIEW.format("RHAISTRAT-1")).exists()

    def test_pass_with_minor_issues_not_re_reviewed_without_edits(self, workdir):
        self._revise(workdir, {"RHAISTRAT-1": MINOR}, revised=False)
        nxt, _ = advance({"phase": "RE_REVIEW_CHECK", "revise_cycle": 0})
        assert nxt == "BATCH_DONE"
        assert (workdir / self.REVIEW.format("RHAISTRAT-1")).exists()

    def test_revised_decomposition_is_re_reviewed_even_if_review_passed(self, workdir):
        self._revise(workdir, {"RHAISTRAT-1": MINOR}, revised=True)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 0}
        nxt, _ = advance(state)
        assert nxt == "RE_REVIEW"
        assert _revise_ids(workdir) == ["RHAISTRAT-1"]
        # Edited artifacts don't use the once-per-batch no-edit allowance.
        assert state["no_edit_re_reviewed"] == []

    @pytest.mark.parametrize("review", [
        {**CLEAN, "score": 9},
        {**CLEAN, "score": None},
        {**CLEAN, "recommendation": "revise"},
        {**CLEAN, "error": "agent crashed"},
        {k: v for k, v in CLEAN.items() if k != "pass"},
        {**FAIL, "pass": True},
        {**CLEAN, "pass": "true"},
        {**CLEAN, "pass": 1},
    ], ids=["low-score", "no-score", "revise-rec", "error", "no-pass",
            "contradictory", "pass-string", "pass-int"])
    def test_non_approving_review_is_re_reviewed_without_edits(self, workdir, review):
        """Each approval criterion matters: pass alone is not approval."""
        self._revise(workdir, {"RHAISTRAT-1": review}, revised=False)
        nxt, _ = advance({"phase": "RE_REVIEW_CHECK", "revise_cycle": 0})
        assert nxt == "RE_REVIEW"

    def test_missing_review_is_re_reviewed(self, workdir):
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        (workdir / self.REVIEW.format("RHAISTRAT-1")).unlink()
        nxt, _ = advance({"phase": "RE_REVIEW_CHECK", "revise_cycle": 0})
        assert nxt == "RE_REVIEW"

    def test_mixed_batch_selects_and_deletes_only_re_reviewed(self, workdir):
        reviews = {"RHAISTRAT-1": MINOR, "RHAISTRAT-2": FAIL,
                   "RHAISTRAT-3": MINOR, "RHAISTRAT-4": CLEAN}
        revised = {"RHAISTRAT-1": False, "RHAISTRAT-2": False,
                   "RHAISTRAT-3": True, "RHAISTRAT-4": True}
        self._revise(workdir, reviews, revised)
        # The clean pass was never sent to revision, so it is never re-reviewed.
        assert _revise_ids(workdir) == ["RHAISTRAT-1", "RHAISTRAT-2", "RHAISTRAT-3"]
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 0}
        nxt, summary = advance(state)
        assert nxt == "RE_REVIEW"
        assert "2 to re-review" in summary
        assert _revise_ids(workdir) == ["RHAISTRAT-2", "RHAISTRAT-3"]
        assert state["no_edit_re_reviewed"] == ["RHAISTRAT-2"]
        exists = {i: (workdir / self.REVIEW.format(i)).exists() for i in reviews}
        assert exists == {"RHAISTRAT-1": True, "RHAISTRAT-2": False,
                          "RHAISTRAT-3": False, "RHAISTRAT-4": True}

    def test_false_negative_recovers_on_re_review(self, workdir):
        """The ticket scenario: one false rejection, then a passing re-review."""
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 0}
        assert self._run_loop(workdir, state, CLEAN) == (1, 0)
        data, _ = read_frontmatter(str(workdir / self.REVIEW.format("RHAISTRAT-1")))
        assert data["pass"] is True

    def test_unchanged_failure_is_re_reviewed_only_once_per_batch(self, workdir):
        """Reviewer keeps failing, revise keeps making no edits: one re-review."""
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 0}
        assert self._run_loop(workdir, state, FAIL) == (1, 1)
        assert state["revise_cycle"] == 1

    def test_edits_after_no_edit_re_review_are_re_reviewed(self, workdir):
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=True)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 1,
                 "no_edit_re_reviewed": ["RHAISTRAT-1"]}
        nxt, _ = advance(state)
        assert nxt == "RE_REVIEW"

    def test_second_unchanged_failure_is_not_re_reviewed(self, workdir):
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 1,
                 "no_edit_re_reviewed": ["RHAISTRAT-1"]}
        nxt, _ = advance(state)
        assert nxt == "BATCH_DONE"
        assert (workdir / self.REVIEW.format("RHAISTRAT-1")).exists()

    @pytest.mark.parametrize("stored, expected", [
        ("RHAISTRAT-1", "BATCH_DONE"),
        ("RHAISTRAT-9, RHAISTRAT-1", "BATCH_DONE"),
        ("RHAISTRAT-9", "RE_REVIEW"),
        (1, "RE_REVIEW"),
    ], ids=["string", "comma-list", "other-id", "non-list"])
    def test_hand_set_allowance_is_normalised(self, workdir, stored, expected):
        """``pipeline_state.py set`` stores strings or ints, not lists."""
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 1,
                 "no_edit_re_reviewed": stored}
        nxt, _ = advance(state)
        assert nxt == expected
        if expected == "RE_REVIEW":
            assert state["no_edit_re_reviewed"][-1] == "RHAISTRAT-1"

    def test_dry_run_records_nothing(self, workdir):
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        state = {"phase": "RE_REVIEW_CHECK", "revise_cycle": 0}
        nxt, _ = advance(state, dry_run=True)
        assert nxt == "RE_REVIEW"
        assert "no_edit_re_reviewed" not in state
        assert (workdir / self.REVIEW.format("RHAISTRAT-1")).exists()

    def test_re_review_missing_pass_field_is_revised_again(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": {k: v for k, v in CLEAN.items() if k != "pass"}})
        (workdir / "tmp/pipeline-revise-ids.txt").write_text("RHAISTRAT-1\n")
        nxt, _ = advance({"phase": "REVISE_CHECK", "revise_cycle": 0})
        assert nxt == "RE_REVISE"

    @pytest.mark.parametrize("content", [None, "---\n: [unclosed\n---\n"],
                             ids=["missing", "unreadable"])
    def test_re_review_missing_or_unreadable_is_revised_again(self, workdir, content):
        _setup(workdir, {"RHAISTRAT-1": None})
        if content is not None:
            (workdir / self.REVIEW.format("RHAISTRAT-1")).write_text(content)
        (workdir / "tmp/pipeline-revise-ids.txt").write_text("RHAISTRAT-1\n")
        nxt, _ = advance({"phase": "REVISE_CHECK", "revise_cycle": 0})
        assert nxt == "RE_REVISE"

    def test_each_batch_gets_fresh_revise_allowances(self, workdir):
        """Batch 1's revise_cycle and no-edit re-reviews must not carry over."""
        (workdir / "tmp/pipeline-batch-2-ids.txt").write_text("RHAISTRAT-1\n")
        state = {"phase": "BATCH_START", "batch": 1, "revise_cycle": 2,
                 "no_edit_re_reviewed": ["RHAISTRAT-1"]}
        nxt, _ = advance(state)
        assert nxt == "FETCH"
        assert state["revise_cycle"] == 0
        assert state["no_edit_re_reviewed"] == []
        self._revise(workdir, {"RHAISTRAT-1": FAIL}, revised=False)
        state["phase"] = "RE_REVIEW_CHECK"
        assert self._run_loop(workdir, state, FAIL) == (1, 1)


class TestResolverGroupSkillInjection:
    """Review finding: the group reading manual must reach the resolver —
    RESOLVE_REPOSITORIES has no policy_stage, so GROUP_SKILL_FILE needs
    its own injection in repository mode."""

    def _next_action(self, workdir, state, monkeypatch):
        import pipeline_state as ps
        monkeypatch.setattr(ps, "_run_script", lambda cmd: None)
        ps._save_state(state)
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ps.cmd_next_action([])
        return yaml.safe_load(buf.getvalue())

    def test_resolve_phase_carries_group_skill_file(self, workdir, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"), workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"), workdir / "skills")
        shutil.copytree(os.path.join(repo, "scripts"), workdir / "scripts")
        from workload import load_registry, policy_digests
        wl = load_registry()["rhaistrat-strategy"]
        out = self._next_action(workdir, {
            "phase": "RESOLVE_REPOSITORIES",
            "repository_mode": True,
            "workload_id": "rhaistrat-strategy",
            "workload_version": wl["version"],
            "workload_digest": wl["_digest"],
            "workload_policies": policy_digests(wl),
            "source_digests": {}}, monkeypatch)
        assert ("GROUP_SKILL_FILE=skills/rhai-group/SKILL.md"
                in out["agents"][0]["vars"])

    def test_resolve_phase_without_repository_mode_has_no_group_skill(
            self, workdir, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"), workdir / "workloads")
        shutil.copytree(os.path.join(repo, "scripts"), workdir / "scripts")
        out = self._next_action(workdir, {
            "phase": "RESOLVE_REPOSITORIES",
            "repository_mode": False,
            "source_digests": {}}, monkeypatch)
        assert "GROUP_SKILL_FILE" not in out["agents"][0]["vars"]


class TestAutoSelectionGroupMismatch:
    """Review finding (round 3): a first-fetch auto-selection that names
    a different group's skill than the loaded snapshots must fail closed,
    not bind one group's manual to another group's snapshots."""

    def _two_groups(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"), workdir / "workloads")
        # Group-agnostic: every workload in the repo binds a group skill,
        # so the whole skills tree comes along — a fixture that copies
        # hand-picked groups breaks the moment a second group exists.
        shutil.copytree(os.path.join(repo, "skills"), workdir / "skills",
                        dirs_exist_ok=True)
        shutil.copytree(
            os.path.join(repo, "skills", "rhai-group"),
            workdir / "skills" / "other-group", dirs_exist_ok=True)
        raw = (workdir / "workloads/rhai-initiative.yaml").read_text()
        variant = (raw
                   .replace("id: rhai-initiative", "id: other-group")
                   .replace("issue_type: Initiative", "issue_type: Other")
                   .replace("skills/rhai-group/SKILL.md",
                            "skills/other-group/SKILL.md"))
        (workdir / "workloads/other-group.yaml").write_text(variant)

    def _state(self, workdir, wid=None):
        st = {"phase": "FETCH", "repository_mode": True}
        if wid:
            st["workload_id"] = wid
        return st

    def test_auto_select_of_other_group_refuses(self, workdir, monkeypatch):
        import json
        self._two_groups(workdir)
        pipeline_state._save_state(self._state(workdir))
        # manifest loaded from the default rhai declaration
        os.makedirs("tmp/repo-resolution/sources", exist_ok=True)
        with open("tmp/repo-resolution/sources/manifest.json", "w") as f:
            json.dump({"config_path": "skills/rhai-group/SKILL.md"}, f)
        with pytest.raises(SystemExit, match="Restart the run"):
            pipeline_state.bind_workload("other-group")

    def test_auto_select_of_same_group_binds(self, workdir, monkeypatch):
        import json
        self._two_groups(workdir)
        pipeline_state._save_state(self._state(workdir))
        os.makedirs("tmp/repo-resolution/sources", exist_ok=True)
        with open("tmp/repo-resolution/sources/manifest.json", "w") as f:
            json.dump({"config_path": "skills/rhai-group/SKILL.md"}, f)
        assert pipeline_state.bind_workload("rhai-initiative") == "rhai-initiative"

    def test_no_manifest_binds_freely(self, workdir, monkeypatch):
        self._two_groups(workdir)
        pipeline_state._save_state(self._state(workdir))
        assert pipeline_state.bind_workload("other-group") == "other-group"


class TestInitWorkloadSourceSelection:
    """Review finding: init --workload must load the selected workload's
    declaration, not the previous run's or the default — real once a
    second group skill exists."""

    def _registry_with_two_groups(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        # Group-agnostic: every workload in the repo binds a group skill,
        # so the whole skills tree comes along.
        shutil.copytree(os.path.join(repo, "skills"), workdir / "skills",
                        dirs_exist_ok=True)
        shutil.copytree(os.path.join(repo, "skills", "rhai-group"),
                        workdir / "skills" / "other-group", dirs_exist_ok=True)
        raw = (workdir / "workloads/rhai-initiative.yaml").read_text()
        variant = (raw
                   .replace("id: rhai-initiative", "id: other-group")
                   .replace("issue_type: Initiative", "issue_type: Other")
                   .replace("skills/rhai-group/SKILL.md",
                            "skills/other-group/SKILL.md"))
        (workdir / "workloads/other-group.yaml").write_text(variant)

    def _init(self, workdir, monkeypatch, *args):
        recorded = {}
        import repository_resolution
        monkeypatch.setattr(
            repository_resolution, "repository_mode", lambda env=None: True)
        monkeypatch.setattr(
            repository_resolution, "ensure_sources",
            lambda config=None: recorded.update(config=config)
                                 or "tmp/repo-resolution/sources/manifest.json")
        pipeline_state.cmd_init(["--workload", *args])
        return recorded.get("config")

    def test_init_loads_the_selected_workloads_skill(self, workdir,
                                                      monkeypatch):
        self._registry_with_two_groups(workdir)
        config = self._init(workdir, monkeypatch, "other-group")
        assert config == "skills/other-group/SKILL.md"

    def test_init_selection_beats_a_previous_workload_state(self, workdir,
                                                            monkeypatch):
        """A previous run's persisted state must not leak its declaration
        into a run that explicitly selects another workload."""
        self._registry_with_two_groups(workdir)
        (workdir / "tmp/pipeline-state.yaml").write_text(
            yaml.safe_dump({"workload_id": "rhai-initiative"}))
        config = self._init(workdir, monkeypatch, "other-group")
        assert config == "skills/other-group/SKILL.md"

    def test_init_without_workload_keeps_the_default_path(self, workdir,
                                                          monkeypatch):
        """No --workload: source selection resolves as before (task flag,
        previous state, or the default declaration) — config stays None."""
        self._registry_with_two_groups(workdir)
        recorded = {}
        import repository_resolution
        monkeypatch.setattr(
            repository_resolution, "repository_mode", lambda env=None: True)
        monkeypatch.setattr(
            repository_resolution, "ensure_sources",
            lambda config=None: recorded.update(config=config)
                                 or "tmp/repo-resolution/sources/manifest.json")
        pipeline_state.cmd_init([])
        assert recorded.get("config") is None


class TestPolicyFileInjection:
    """ADR 0166: dispatch binds POLICY_FILE from the bound descriptor."""

    def _next_action(self, workdir, state):
        import pipeline_state as ps
        ps._save_state(state)
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ps.cmd_next_action([])
        return yaml.safe_load(buf.getvalue())

    def test_decompose_wave_carries_policy_file(self, workdir):
        out = self._next_action(workdir, {"phase": "DECOMPOSE"})
        assert out["action"] == "launch_wave"
        assert out["phase"] == "DECOMPOSE"
        assert ("POLICY_FILE=workloads/policies/rhai/v1/decompose.md"
                in out["agents"][0]["vars"])

    def test_decompose_wave_carries_group_skill_file(self, workdir):
        out = self._next_action(workdir, {"phase": "DECOMPOSE"})
        assert ("GROUP_SKILL_FILE=skills/rhai-group/SKILL.md"
                in out["agents"][0]["vars"])

    def test_bound_workload_resolves_its_policy(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        # Binding before dispatch (qodo #1): a bound run's next-action
        # verifies its saved binding first, so the synthetic state needs
        # the same full record init --workload writes.
        from workload import load_registry, policy_digests
        wl = load_registry()["rhai-initiative"]
        out = self._next_action(workdir, {
            "phase": "DECOMPOSE",
            "workload_id": "rhai-initiative",
            "workload_version": wl["version"],
            "workload_digest": wl["_digest"],
            "workload_policies": policy_digests(wl),
            "source_digests": {}})
        assert ("POLICY_FILE=workloads/policies/rhai/v1/decompose.md"
                in out["agents"][0]["vars"])

    def test_bound_workload_resolves_its_group_skill(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"), workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"), workdir / "skills")
        shutil.copytree(workdir / "skills" / "rhai-group",
                        workdir / "skills" / "other-group")
        raw = (workdir / "workloads/rhai-initiative.yaml").read_text()
        variant = (raw
                   .replace("id: rhai-initiative", "id: other-group")
                   .replace("issue_type: Initiative", "issue_type: Other")
                   .replace("skills/rhai-group/SKILL.md",
                            "skills/other-group/SKILL.md"))
        (workdir / "workloads/other-group.yaml").write_text(variant)
        from workload import load_registry, policy_digests
        wl = load_registry()["other-group"]
        out = self._next_action(workdir, {
            "phase": "DECOMPOSE",
            "workload_id": "other-group",
            "workload_version": wl["version"],
            "workload_digest": wl["_digest"],
            "workload_policies": policy_digests(wl),
            "source_digests": {}})
        assert ("GROUP_SKILL_FILE=skills/other-group/SKILL.md"
                in out["agents"][0]["vars"])

    def test_bound_workload_without_group_skill_stops_dispatch(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"), workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        path = workdir / "workloads/rhai-initiative.yaml"
        path.write_text(path.read_text().replace(
            "group_skill: skills/rhai-group/SKILL.md\n", ""))
        from workload import load_registry, policy_digests
        wl = load_registry()["rhai-initiative"]
        with pytest.raises(SystemExit, match="has no group_skill"):
            self._next_action(workdir, {
                "phase": "DECOMPOSE",
                "workload_id": "rhai-initiative",
                "workload_version": wl["version"],
                "workload_digest": wl["_digest"],
                "workload_policies": policy_digests(wl),
                "source_digests": {}})

    def test_changed_policy_refuses_dispatch_before_waves(self, workdir):
        """qodo #1 regression: a policy file edited mid-run must stop
        dispatch itself — not launch one more wave under the changed
        rules and fail only at the next advance."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        from workload import load_registry, policy_digests
        wl = load_registry()["rhai-initiative"]
        import pipeline_state as ps
        state = {"phase": "DECOMPOSE",
                 "workload_id": "rhai-initiative",
                 "workload_version": wl["version"],
                 "workload_digest": wl["_digest"],
                 "workload_policies": policy_digests(wl),
                 "source_digests": {}}
        ps._save_state(state)
        # an edit AFTER init changes the policy digest
        pol = workdir / "workloads/policies/rhai/v1/decompose.md"
        pol.write_text(pol.read_text() + "\n<!-- mid-run edit -->\n")
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with pytest.raises(SystemExit):
                ps.cmd_next_action([])

    def test_bound_workload_without_policy_stops_dispatch(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        # A workload id not in the registry must stop dispatch, not
        # silently launch agents against an unknown policy.
        with pytest.raises(SystemExit):
            self._next_action(workdir, {"phase": "DECOMPOSE",
                                        "workload_id": "no-such-workload"})

    def test_policy_stages_declared_for_all_policy_phases(self):
        for phase, stage in [("DECOMPOSE", "decompose"),
                             ("REVIEW_DECOMP", "review"),
                             ("REVISE_DECOMP", "revise"),
                             ("RE_REVIEW", "review"),
                             ("RE_REVISE", "revise")]:
            assert PHASE_CONFIG[phase]["policy_stage"] == stage


class TestRoutingGate:
    """ADR 0166: review routing and the submission gate share pass_score."""

    def _registry_with_strict_workload(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        strict = (workdir / "workloads/rhai-initiative.yaml").read_text()
        strict = strict.replace("id: rhai-initiative", "id: strict-workload")
        strict = strict.replace("issue_type: Initiative", "issue_type: Strict")
        (workdir / "workloads/strict-workload.yaml").write_text(strict)
        # thresholds live in the scoring policy, not the descriptor
        scoring = (workdir / "workloads/policies/rhai/v1/scoring.yaml").read_text()
        scoring = scoring.replace("pass_score: 10", "pass_score: 12")
        (workdir / "workloads/policies/rhai/v1/scoring.yaml").write_text(scoring)

    def test_legacy_routing_threshold_is_ten(self, workdir):
        _setup(workdir, {"RHAISTRAT-1": CLEAN})  # score 14 > 10
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "BATCH_DONE"
        _setup(workdir, {"RHAISTRAT-1": MINOR})  # score 13, has issues
        nxt, _ = advance({"phase": "REVIEW_DECOMP"})
        assert nxt == "REVISE_DECOMP"

    def test_bound_workload_threshold_routes(self, workdir):
        self._registry_with_strict_workload(workdir)
        from workload import load_registry, policy_digests
        wl = load_registry()["strict-workload"]
        state = {"phase": "REVIEW_DECOMP", "workload_id": "strict-workload",
                 "workload_digest": wl["_digest"],
                 "workload_policies": policy_digests(wl),
                 "source_digests": {}}
        # score 10, pass, accept, no issues: clean only under the legacy
        # threshold — the strict workload's pass_score is 12.
        review = {"score": 10, "pass": True, "recommendation": "accept",
                  "issues": []}
        _setup(workdir, {"RHAISTRAT-1": review})
        nxt, _ = advance(dict(state))
        assert nxt == "REVISE_DECOMP"
        review["score"] = 12
        _setup(workdir, {"RHAISTRAT-1": review})
        nxt, _ = advance(dict(state))
        assert nxt == "BATCH_DONE"


class TestRetryRebindsSources:
    def test_fetch_advance_rebinds_changed_source(self, workdir):
        """A retry that re-fetched changed content re-binds at the FETCH
        boundary instead of being rejected as a mid-run change."""
        import hashlib
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("strategy v1\n")
        stale = hashlib.sha256(b"strategy v1\n").hexdigest()
        src.write_text("strategy v2 (re-fetched)\n")
        state = {"phase": "FETCH",
                 "source_digests": {"RHAISTRAT-1": stale}}
        nxt, _ = advance(state)
        assert nxt == "DECOMPOSE"
        assert state["source_digests"]["RHAISTRAT-1"] == \
            hashlib.sha256(b"strategy v2 (re-fetched)\n").hexdigest()


class TestSkillContract:
    def test_skill_init_line_forwards_every_init_flag(self):
        """Every flag pipeline_state.py init accepts must appear in the
        SKILL.md init command (fullsend review: --workload was parsed
        in setup but dropped by the init line, so the skill entry point
        never bound a workload)."""
        import re
        import subprocess
        import sys
        script = os.path.join(os.path.dirname(__file__), "..",
                              "scripts", "pipeline_state.py")
        help_text = subprocess.run(
            [sys.executable, script, "init", "--help"],
            capture_output=True, text=True).stdout
        flags = set(re.findall(r"(--[a-z-]+)", help_text)) - {"--help"}
        assert flags, "could not read init flags"
        skill = open(os.path.join(
            os.path.dirname(__file__), "..",
            "skills/epic-decompose/SKILL.md")).read()
        init_cmd = re.search(
            r"python3 scripts/pipeline_state\.py init[^\n]*", skill)
        assert init_cmd, "init command not found in SKILL.md"
        for flag in flags:
            assert flag in init_cmd.group(0), \
                f"init supports {flag} but the SKILL.md line drops it"


class TestBatchStartPurge:
    """A leftover strategy file from another workload must not skip
    FETCH (whose completion is file existence) past the door checks."""

    def _strat(self, workdir, sid, workload_id=None):
        path = workdir / f"artifacts/strat-tasks/{sid}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        fm = {"strat_id": sid}
        if workload_id:
            fm["workload_id"] = workload_id
        path.write_text("---\n" + yaml.dump(fm) + "---\nbody\n")

    def _bound(self):
        from workload import load_registry, policy_digests
        wl = load_registry()["rhai-initiative"]
        return {"phase": "BATCH_START",
                "workload_id": "rhai-initiative",
                "workload_digest": wl["_digest"],
                "workload_policies": policy_digests(wl),
                "source_digests": {}}

    def test_foreign_workload_file_is_purged(self, workdir):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text(
            "RHAISTRAT-1\nRHAISTRAT-2\nRHAISTRAT-3\n")
        self._strat(workdir, "RHAISTRAT-1", workload_id="rhaistrat-strategy")
        self._strat(workdir, "RHAISTRAT-2")  # legacy file, no workload_id
        self._strat(workdir, "RHAISTRAT-3", workload_id="rhai-initiative")
        state = self._bound()
        advance(state)
        assert not (workdir / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()
        assert not (workdir / "artifacts/strat-tasks/RHAISTRAT-2.md").exists()
        assert (workdir / "artifacts/strat-tasks/RHAISTRAT-3.md").exists()

    def test_legacy_run_never_purges(self, workdir):
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text("RHAISTRAT-1\n")
        self._strat(workdir, "RHAISTRAT-1")
        advance({"phase": "BATCH_START"})
        assert (workdir / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()

    def test_foreign_purge_takes_downstream_artifacts(self, workdir):
        """A foreign strategy's epics and reviews were produced under
        that workload too — they must not ride into this run's
        submission glob."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text("RHAISTRAT-1\n")
        self._strat(workdir, "RHAISTRAT-1", workload_id="rhaistrat-strategy")
        for rel in ("artifacts/epic-tasks/RHAISTRAT-1-E001.md",
                    "artifacts/epic-tasks/RHAISTRAT-1-decomposition.md",
                    "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md"):
            p = workdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("stale\n")
        state = self._bound()
        advance(state)
        assert not (workdir / "artifacts/strat-tasks/RHAISTRAT-1.md").exists()
        assert not (workdir / "artifacts/epic-tasks/RHAISTRAT-1-E001.md").exists()
        assert not (workdir / "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md").exists()


class TestBindingStrictness:
    def test_missing_policy_entry_rejects(self, workdir):
        """The recorded policy set must match the workload's exactly."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        from workload import load_registry, policy_digests
        wl = load_registry()["rhai-initiative"]
        policies = policy_digests(wl)
        policies.pop("revise")
        state = {"workload_id": "rhai-initiative",
                 "workload_digest": wl["_digest"],
                 "workload_policies": policies}
        from pipeline_state import check_binding
        assert check_binding(state) is False

    def test_unbound_present_source_rejects(self, workdir):
        """A file that appeared past the FETCH boundary cannot ride
        along unbound. Phase pinned explicitly (jctanner E6): the
        exemption tuple flipped three times in 36 hours — this test is
        the contract that DECOMPOSE refuses."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        from workload import load_registry, policy_digests
        wl = load_registry()["rhai-initiative"]
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("appeared mid-run\n")
        state = {"phase": "DECOMPOSE",
                 "workload_id": "rhai-initiative",
                 "workload_digest": wl["_digest"],
                 "workload_policies": policy_digests(wl),
                 "source_digests": {}}
        from pipeline_state import check_binding
        assert check_binding(state) is False
        assert check_binding(state, dry_run=True) is True

    @pytest.mark.parametrize("phase", ["BATCH_START", "FETCH"])
    def test_source_producing_phases_allow_unbound_sources(self, workdir,
                                                           phase):
        """E6: BATCH_START and FETCH are source-producing — sources are
        not bound until FETCH completes (advance() records them), so an
        unbound source there is normal, not a refusal. This pins the
        ae21ab2 FETCH-stall fix as a unit contract."""
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        shutil.copytree(os.path.join(repo, "workloads"),
                        workdir / "workloads")
        shutil.copytree(os.path.join(repo, "skills"),
                        workdir / "skills")
        from workload import load_registry, policy_digests
        wl = load_registry()["rhai-initiative"]
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("just fetched, not yet bound\n")
        state = {"phase": phase,
                 "workload_id": "rhai-initiative",
                 "workload_digest": wl["_digest"],
                 "workload_policies": policy_digests(wl),
                 "source_digests": {}}
        from pipeline_state import check_binding
        assert check_binding(state) is True


class TestArtifactTemplateVar:
    def test_decompose_wave_carries_artifact_template(self, workdir):
        import pipeline_state as ps
        ps._save_state({"phase": "DECOMPOSE"})
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ps.cmd_next_action([])
        out = yaml.safe_load(buf.getvalue())
        assert ("ARTIFACT_TEMPLATE=workloads/policies/rhai/v1/artifacts.md"
                in out["agents"][0]["vars"])
