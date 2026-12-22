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


class TestBoundSourceDigestIsWholeFile:
    """Fingerprint-model regression (qodo #13 chain): the strategy file
    is read-only after fetch — the old post-label re-anchor and its
    digest-exclusion complexity are gone — so the binding digest is the
    whole file and ANY post-fetch byte change refuses resume."""

    def _fetch_shaped(self, workdir, body="body text"):
        (workdir / "tmp/pipeline-active-ids.txt").write_text("RHAISTRAT-1\n")
        src = workdir / "artifacts/strat-tasks/RHAISTRAT-1.md"
        src.write_text(
            "---\n" + yaml.dump(
                {"strat_id": "RHAISTRAT-1",
                 "workload_id": "rhaistrat-strategy",
                 "source_fingerprint": "a" * 64},
                default_flow_style=False, sort_keys=False)
            + "---\n\n" + body + "\n")
        return src

    def test_post_fetch_rewrite_refuses_resume(self, workdir):
        import pipeline_state as ps
        src = self._fetch_shaped(workdir)
        state_ps = {"phase": "FETCH", "workload_id": "rhaistrat-strategy"}
        ps._record_source_digests(state_ps)
        bound = state_ps["source_digests"]["RHAISTRAT-1"]
        src.write_text(src.read_text().replace("body text", "body edited"))
        assert not ps.check_binding({
            **_bound_state("FETCH"),
            "source_digests": {"RHAISTRAT-1": bound}})

    def test_untouched_file_keeps_binding(self, workdir):
        import pipeline_state as ps
        src = self._fetch_shaped(workdir)
        bound = ps._sha256_file(str(src))
        assert ps.check_binding({
            **_bound_state("FETCH"),
            "source_digests": {"RHAISTRAT-1": bound}})


class TestNextActionAroundFetch:
    """E6: pin the FETCH boundary through next-action — the wave-stall
    (fixed in ae21ab2) was next-action refusing freshly fetched sources
    that advance() had not bound yet. These are the unit contracts the
    e2es proved but no test pinned."""

    def _run_next_action(self):
        import contextlib
        import io
        import pipeline_state as ps
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ps.cmd_next_action([])
        return yaml.safe_load(buf.getvalue())

    def test_next_action_during_fetch_dispatches_fetch(self, workdir):
        """Sources not yet fetched are unbound by construction; the
        dispatch must launch the fetch wave, not refuse on binding."""
        (workdir / "tmp/pipeline-active-ids.txt").write_text(
            "RHAISTRAT-1234\n")
        import pipeline_state as ps
        ps._save_state(_bound_state(phase="FETCH"))
        out = self._run_next_action()
        assert out["action"] == "launch_wave"
        assert out["agents"][0]["prompt_file"].endswith("fetch-agent.md")

    def test_next_action_after_fresh_fetch_dispatches_decompose(self, workdir):
        """A freshly fetched source exists but is not bound until FETCH
        completes: next-action must advance (binding the digests) and
        dispatch the decompose wave under the workload's policies."""
        (workdir / "tmp/pipeline-active-ids.txt").write_text(
            "RHAISTRAT-1234\n")
        (workdir / "artifacts/strat-tasks/RHAISTRAT-1234.md").write_text(
            "fetched strategy\n")
        import pipeline_state as ps
        ps._save_state(_bound_state(phase="FETCH"))
        out = self._run_next_action()
        assert out["action"] == "launch_wave"
        agent = out["agents"][0]
        assert agent["prompt_file"].endswith("decompose-agent.md")
        # The workload's policy is bound into the agent vars (ADR 0166).
        assert ("POLICY_FILE=workloads/policies/rhai/v1/decompose.md"
                in agent["vars"])
        # The advance bound the freshly fetched source.
        state = ps._load_state()
        assert "RHAISTRAT-1234" in state["source_digests"]


class TestMissingPolicyRefusal:
    """Dispatch refuses to bind policy paths missing from disk.

    The #152 incident ran end-to-end with POLICY_FILE pointing at nothing:
    the agents searched for it in vain and improvised a blind
    decomposition — exit 0, plausible output. The bound-workload path
    already refuses inside load_registry; these pin the legacy fallback
    and the binding choke point.
    """

    def test_legacy_fallback_missing_policy_refuses(self, tmp_path, monkeypatch):
        """No workloads/ at all (the #152 workspace): dispatch must refuse
        rather than bind a path that does not exist."""
        monkeypatch.chdir(tmp_path)  # empty dir — no workloads anywhere
        from pipeline_state import _policy_file_for
        with pytest.raises(SystemExit, match="does not exist"):
            _policy_file_for({"workload_id": None}, "decompose")

    def test_legacy_fallback_missing_artifact_template_refuses(
            self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from pipeline_state import _artifact_template_for
        with pytest.raises(SystemExit, match="does not exist"):
            _artifact_template_for({"workload_id": None})

    def test_legacy_fallback_present_policy_passes(self, workdir):
        """The guard does not break the normal legacy flow."""
        from pipeline_state import _policy_file_for
        path = _policy_file_for({"workload_id": None}, "decompose")
        assert os.path.isfile(path)

    def test_bound_workload_missing_policy_file_refuses(self, workdir):
        """A registry with a deleted policy file stays fail-closed at the
        binding, naming the failure."""
        state = _bound_state()  # bind while the file is still present
        os.remove(os.path.join(workdir, "workloads/policies/rhai/v1/revise.md"))
        from pipeline_state import _policy_file_for
        with pytest.raises(SystemExit):
            _policy_file_for(state, "revise")

    def test_undecodable_policy_content_does_not_crash_the_guard(
            self, tmp_path, monkeypatch):
        """The guard verifies access, not content (qodo, PR #158).

        _require_readable used to open the policy in text mode with the
        process-default encoding: under an ASCII locale the shipped UTF-8
        decompose.md raised a raw UnicodeDecodeError (a ValueError, not
        the OSError the guard catches) and dispatch crashed with a
        traceback instead of a controlled message. The registry reads
        policies as raw bytes; the guard must too. Pinned with bytes that
        no encoding decodes, so it fails on any host locale.
        """
        monkeypatch.chdir(tmp_path)
        policy = tmp_path / "policy.md"
        policy.write_bytes(b"# policy\n\xff\xfe undecodable\n")
        from pipeline_state import _require_readable
        # Readable is readable: the guard passes the path through; any
        # content validation belongs to the registry, which reads bytes.
        assert _require_readable(str(policy), "test policy") == str(policy)
