#!/usr/bin/env python3
"""Tests for ADR 0166 workload resolution — fail-closed current_workload."""
import os
import shutil
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from workload import current_workload

REPO = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shutil.copytree(os.path.join(REPO, "workloads"), tmp_path / "workloads")
    shutil.copytree(os.path.join(REPO, "skills", "rhai-group"),
                    tmp_path / "skills" / "rhai-group")
    return tmp_path


def _bind(workdir, wid):
    (workdir / "tmp").mkdir(exist_ok=True)
    with open("tmp/pipeline-state.yaml", "w") as f:
        yaml.safe_dump({"workload_id": wid}, f)


class TestCurrentWorkload:
    def test_no_workload_requested_is_legacy(self, workdir):
        assert current_workload() is None

    def test_state_bound_workload_resolves(self, workdir):
        _bind(workdir, "rhai-initiative")
        assert current_workload()["id"] == "rhai-initiative"

    def test_unknown_workload_rejects(self, workdir):
        _bind(workdir, "no-such-workload")
        with pytest.raises(SystemExit, match="not in the registry"):
            current_workload()

    def test_broken_registry_rejects(self, workdir):
        """A bound run never silently degrades to the unchecked flow."""
        _bind(workdir, "rhai-initiative")
        (workdir / "workloads/policies/rhai/v1/decompose.md").unlink()
        with pytest.raises(SystemExit, match="cannot be loaded"):
            current_workload()

    def test_corrupt_state_rejects(self, workdir):
        (workdir / "tmp").mkdir(exist_ok=True)
        (workdir / "tmp/pipeline-state.yaml").write_text("{{{")
        with pytest.raises(SystemExit, match="cannot read"):
            current_workload()


class TestStateAuthority:
    """With WORKLOAD_ID removed, the state is the single selection
    authority: the environment cannot pick a workload dispatch,
    binding and routing do not see."""

    def test_environment_never_selects(self, workdir, monkeypatch):
        monkeypatch.setenv("WORKLOAD_ID", "rhai-initiative")
        assert current_workload() is None

    def test_legacy_state_stays_legacy(self, workdir):
        (workdir / "tmp").mkdir(exist_ok=True)
        with open("tmp/pipeline-state.yaml", "w") as f:
            yaml.safe_dump({"phase": "DECOMPOSE"}, f)
        assert current_workload() is None


class TestDowngradeGuardEvidence:
    def test_legacy_state_with_source_digests_runs(self, tmp_path,
                                                   monkeypatch):
        """qodo #5: legacy runs record source digests at FETCH too —
        they are not bound-run evidence, and counting them bricked a
        plain legacy run at submit (the 2026-12-11 CI dry run)."""
        import sys
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tmp").mkdir()
        (tmp_path / "tmp/pipeline-state.yaml").write_text(yaml.dump(
            {"phase": "DECOMPOSE", "source_digests": {"RHAISTRAT-1": "ab"}}))
        import importlib
        import workload
        importlib.reload(workload)
        assert workload.current_workload() is None

    def test_binding_without_workload_id_still_refuses(self, tmp_path,
                                                       monkeypatch):
        import sys
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tmp").mkdir()
        (tmp_path / "tmp/pipeline-state.yaml").write_text(yaml.dump(
            {"workload_digest": "deadbeef"}))
        import importlib
        import workload
        importlib.reload(workload)
        with pytest.raises(SystemExit, match="no workload_id"):
            workload.current_workload()
