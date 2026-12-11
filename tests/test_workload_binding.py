#!/usr/bin/env python3
"""Tests for ADR 0166 workload binding — digest checks at stage boundaries."""
import hashlib
import os
import shutil
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from pipeline_state import advance, check_binding
from workload import load_registry, policy_digests

REPO = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for d in ("tmp", "artifacts/strat-tasks", "artifacts/epic-tasks"):
        (tmp_path / d).mkdir(parents=True)
    # The real registry (descriptors, schema, policies) from the repo.
    shutil.copytree(os.path.join(REPO, "workloads"), tmp_path / "workloads")
    return tmp_path


def _bound_state(phase="DECOMPOSE"):
    wl = load_registry()["rhai-initiative"]
    return {
        "phase": phase,
        "workload_id": wl["id"],
        "workload_version": wl["version"],
        "workload_digest": wl["_digest"],
        "workload_policies": policy_digests(wl),
        "source_digests": {},
    }


def _digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


class TestCheckBinding:
    def test_legacy_run_without_workload_passes(self, workdir):
        """Omission keeps today's single-workload flow (flow guarantee)."""
        assert check_binding({"phase": "DECOMPOSE"}) is True

    def test_fresh_binding_passes(self, workdir):
        assert check_binding(_bound_state()) is True

    def test_changed_descriptor_refuses_resume(self, workdir):
        state = _bound_state()
        state["workload_digest"] = "0" * 64
        assert check_binding(state) is False

    def test_unknown_workload_refuses_resume(self, workdir):
        state = _bound_state()
        state["workload_id"] = "no-such-workload"
        assert check_binding(state) is False

    def test_changed_policy_refuses_resume(self, workdir):
        state = _bound_state()
        state["workload_policies"] = dict(state["workload_policies"],
                                          decompose="0" * 64)
        assert check_binding(state) is False

    def test_changed_policy_file_refuses_resume(self, workdir):
        state = _bound_state()
        p = workdir / "workloads/policies/rhai/v1/decompose.md"
        p.write_text(p.read_text() + "\nchanged mid-run\n")
        assert check_binding(state) is False

    def test_changed_source_file_refuses_resume(self, workdir):
        state = _bound_state()
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1234.md"
        src.write_text("strategy v1\n")
        state["source_digests"] = {
            "RHAISTRAT-1234": _digest_bytes(b"strategy v1\n")}
        assert check_binding(state) is True
        src.write_text("strategy v2\n")
        assert check_binding(state) is False

    def test_missing_source_file_refuses_resume(self, workdir):
        state = _bound_state()
        state["source_digests"] = {"RHAISTRAT-9999": "0" * 64}
        assert check_binding(state) is False


class TestAdvanceBinding:
    def test_advance_refuses_changed_binding(self, workdir):
        state = _bound_state()
        state["workload_digest"] = "0" * 64
        with pytest.raises(SystemExit, match="binding changed"):
            advance(state)

    def test_fetch_transition_records_source_digests(self, workdir):
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1234\n")
        (workdir / "artifacts/strat-tasks/RHAISTRAT-1234.md").write_text(
            "fetched strategy\n")
        state = _bound_state(phase="FETCH")
        nxt, _ = advance(state)
        assert nxt == "DECOMPOSE"
        assert state["source_digests"]["RHAISTRAT-1234"] == \
            _digest_bytes(b"fetched strategy\n")

    def test_fetch_transition_dry_run_records_nothing(self, workdir):
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1234\n")
        (workdir / "artifacts/strat-tasks/RHAISTRAT-1234.md").write_text(
            "fetched strategy\n")
        state = _bound_state(phase="FETCH")
        advance(state, dry_run=True)
        assert not state["source_digests"]

    def test_fetch_transition_without_workload_still_records(self, workdir):
        """Legacy runs bind their sources too once FETCH produced them."""
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1234\n")
        (workdir / "artifacts/strat-tasks/RHAISTRAT-1234.md").write_text(
            "fetched strategy\n")
        state = {"phase": "FETCH"}
        advance(state)
        assert state["source_digests"]["RHAISTRAT-1234"] == \
            _digest_bytes(b"fetched strategy\n")


class TestInitPersistsBinding:
    def test_init_workload_writes_full_binding(self, workdir):
        """cmd_init --workload persists id, version, descriptor digest,
        and every policy digest — the record the boundaries re-check."""
        import pipeline_state as ps
        from workload import load_registry, policy_digests
        ps.cmd_init(["--workload", "rhai-initiative"])
        state = yaml.safe_load(open("tmp/pipeline-state.yaml"))
        wl = load_registry()["rhai-initiative"]
        assert state["workload_id"] == "rhai-initiative"
        assert state["workload_version"] == wl["version"]
        assert state["workload_digest"] == wl["_digest"]
        assert state["workload_policies"] == policy_digests(wl)


class TestBatchStartAllowsUnboundSources:
    def test_fresh_init_over_leftover_artifacts_advances(self, workdir):
        """Grounded-e2e regression: BATCH_START is entering FETCH — a
        same-workload file kept by the purge plus a leftover active-ids
        file must not trip the unbound-source rule before FETCH re-binds."""
        from workload import load_registry, policy_digests
        wl = load_registry()["rhaistrat-strategy"]
        (workdir / "tmp").mkdir(exist_ok=True)
        (workdir / "tmp/pipeline-batch-1-ids.txt").write_text("RHAISTRAT-1\n")
        # leftover from an earlier crashed run of the SAME workload
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("---\n" + yaml.dump(
            {"strat_id": "RHAISTRAT-1",
             "workload_id": "rhaistrat-strategy"}) + "---\nbody\n")
        state = {"phase": "BATCH_START", "workload_id": "rhaistrat-strategy",
                 "workload_digest": wl["_digest"],
                 "workload_policies": policy_digests(wl)}
        nxt, _ = advance(state)  # must not raise
        assert nxt == "FETCH"
        # and the FETCH boundary re-binds it
        state["phase"] = "FETCH"
        nxt, _ = advance(state)
        assert nxt == "DECOMPOSE"
        assert "RHAISTRAT-1" in state["source_digests"]


class TestForeignSourcePurge:
    def test_purge_removes_downstream_and_resolution_records(self, workdir):
        """Review-round finding: the purge dropped the strategy and its
        epic/review files but left artifacts/repo-resolution/{sid}-* —
        and the leftover resolve-complete marker would make
        RESOLVE_REPOSITORIES treat a purged ID as already resolved."""
        import pipeline_state as ps
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        rels = ["artifacts/strat-tasks/RHAISTRAT-1.md",
                "artifacts/epic-tasks/RHAISTRAT-1-decomposition.md",
                "artifacts/epic-reviews/RHAISTRAT-1-decomp-review.md",
                "artifacts/repo-resolution/RHAISTRAT-1-result.json",
                "artifacts/repo-resolution/RHAISTRAT-1-resolve-complete"]
        for rel in rels:
            p = workdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
        # fetched under a different workload — must be purged
        (workdir / rels[0]).write_text(
            "---\n" + yaml.dump({"strat_id": "RHAISTRAT-1",
                                 "workload_id": "other-workload"})
            + "---\nbody\n")
        ps._purge_foreign_sources({"workload_id": "rhaistrat-strategy"})
        for rel in rels:
            assert not (workdir / rel).exists(), rel

    def test_same_workload_source_survives_purge(self, workdir):
        import pipeline_state as ps
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        src.write_text("---\n" + yaml.dump(
            {"strat_id": "RHAISTRAT-1",
             "workload_id": "rhaistrat-strategy"}) + "---\nbody\n")
        ps._purge_foreign_sources({"workload_id": "rhaistrat-strategy"})
        assert src.exists()


class TestInitReprocessMarker:
    def test_init_reprocess_writes_marker_and_fresh_init_clears_it(self, workdir):
        """--reprocess is the operator's escape from the workload skip
        policy (round-8 review: fetch-one refused an already-processed
        issue and nothing in the pipeline could pass --reprocess). init
        records it; a new init must not inherit a stale marker."""
        import pipeline_state as ps
        ps.cmd_init(["--reprocess"])
        assert (workdir / "tmp/fetch-reprocess").exists()
        ps.cmd_init([])
        assert not (workdir / "tmp/fetch-reprocess").exists()


class TestSourceDigestExcludesAnchor:
    def _fetch_shaped(self, workdir, body="body text"):
        """A file byte-identical to how _write_strategy writes it —
        including the blank line after the closing delimiter that the
        generic frontmatter writer would eat."""
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        src.write_text(
            "---\n" + yaml.dump(
                {"strat_id": "RHAISTRAT-1",
                 "workload_id": "rhaistrat-strategy",
                 "source_updated": "T1"},
                default_flow_style=False, sort_keys=False)
            + "---\n\n" + body + "\n")
        return src

    def test_real_refresh_keeps_binding(self, workdir):
        """Rounds 9-10 High chain: the post-label re-anchor must survive
        the REAL refresh path (a byte-exact line splice, not a mocked
        one and not the generic frontmatter writer, which re-serializes
        the file and breaks the bound digest)."""
        import pipeline_state as ps
        import submit
        src = self._fetch_shaped(workdir)
        state_ps = {"phase": "FETCH", "workload_id": "rhaistrat-strategy"}
        ps._record_source_digests(state_ps)
        bound = state_ps["source_digests"]["RHAISTRAT-1"]
        submit._refresh_source_updated("artifacts", "RHAISTRAT-1", "T2")
        import artifact_utils
        data, _ = artifact_utils.read_frontmatter(str(src))
        assert data["source_updated"] == "T2"
        assert ps.check_binding({
            **_bound_state("FETCH"),
            "source_digests": {"RHAISTRAT-1": bound}})

    def test_body_line_source_updated_is_covered(self, workdir):
        """The exclusion is scoped to the frontmatter anchor: a BODY
        line starting with 'source_updated:' is content and changes the
        digest."""
        import pipeline_state as ps
        src = self._fetch_shaped(workdir, body="source_updated: in body")
        bound = ps._source_digest(str(src))
        src.write_text(src.read_text().replace(
            "source_updated: in body", "source_updated: EDITED"))
        assert ps._source_digest(str(src)) != bound

    def test_source_content_edit_still_refuses(self, workdir):
        """Excluding the anchor must not blunt the guard: any content
        change below it still refuses the resume."""
        import pipeline_state as ps
        src = self._fetch_shaped(workdir)
        bound = ps._source_digest(str(src))
        src.write_text(src.read_text().replace("body text", "body TEXT edited"))
        assert not ps.check_binding({
            **_bound_state("FETCH"),
            "source_digests": {"RHAISTRAT-1": bound}})
