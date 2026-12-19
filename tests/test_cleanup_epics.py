#!/usr/bin/env python3
"""cleanup_epics.py's descriptor-driven targets (ADR 0166, qodo #15).

The operator's undo tool must reach exactly what the submitter creates:
project, issue type, created and processed labels, and the accepted
strategy-key pattern all follow the selected workload; without one, the
legacy RHAI/Epic values this tool always had are byte-identical."""
import os
import sys

import pytest
import yaml
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import cleanup_epics as ce


class TestLegacyFallback:
    def test_no_workload_keeps_historical_defaults(self):
        t = ce._resolve_target(None)
        assert t == {"project": "RHAI",
                     "issue_type": "Epic",
                     "created_label": "epic-creator-auto-created",
                     "processed_label": "epic-creator-auto-decomposed",
                     "id_pattern": r"RHAISTRAT-\d+"}


class TestDescriptorDriven:
    def _custom(self, tmp_path, monkeypatch):
        import shutil
        repo = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"),
                        tmp_path / "workloads")
        (tmp_path / "workloads/custom.yaml").write_text(yaml.dump({
            "schema_version": 1,
            "id": "custom",
            "version": 1,
            "source": {
                "project": "MYPROJ",
                "issue_type": "Feature",
                "processed_label": "custom-processed",
                "id_pattern": "^MYPROJ-\\d+$",
                "attachment_template": "{key}-strategy.md",
                "ready_labels": ["approved"],
                "skip_policy": "processed-label",
                "handoff_type": "attachment",
                "identity_fields": ["strat_id"],
            },
            "submission": {
                "project": "MYSUB",
                "issue_type": "Story",
                "parent": {"relation": "parent"},
                "dependency_link_type": "Blocks",
                "labels": {"created": "custom-created"},
            },
            "planning": {
                "scoring": "workloads/policies/rhai/v1/scoring.yaml",
                "artifact_template":
                    "workloads/policies/rhai/v1/artifacts.md",
                "decompose": "workloads/policies/rhai/v1/decompose.md",
                "review": "workloads/policies/rhai/v1/review.md",
                "revise": "workloads/policies/rhai/v1/revise.md",
                "components": {"project": "RHAI",
                               "file": ".context/rhai-components.txt"},
            },
        }))
        import workload
        monkeypatch.setattr(workload, "WORKLOADS_DIR", tmp_path / "workloads")
        return workload.load_registry(tmp_path / "workloads")

    def test_custom_workload_drives_every_value(self, tmp_path, monkeypatch):
        reg = self._custom(tmp_path, monkeypatch)
        t = ce._resolve_target(reg["custom"])
        assert t["project"] == "MYSUB"
        assert t["issue_type"] == "Story"
        assert t["created_label"] == "custom-created"
        assert t["processed_label"] == "custom-processed"
        assert t["id_pattern"] == "^MYPROJ-\\d+$"

    def test_shipped_workloads_keep_legacy_equivalents(self):
        from workload import load_registry
        reg = load_registry()
        for wid in ("rhaistrat-strategy", "rhai-initiative"):
            t = ce._resolve_target(reg[wid])
            # both shipped workloads submit RHAI Epics, exactly what the
            # legacy tool hardcoded
            assert t["project"] == "RHAI" and t["issue_type"] == "Epic"
            assert (t["created_label"]
                    == "epic-creator-auto-created")


class TestWorkloadResolutionFailures:
    """AISDLC-991 WI-11: a registry that cannot load or an unknown
    --workload id (ValueError from load_registry/select_workload) exits 2
    like current_workload's SystemExit — fail closed, never fall back to
    the legacy targets."""

    def test_unknown_workload_flag_exits_2(self, tmp_path, monkeypatch,
                                           capsys):
        import shutil
        repo = os.path.join(os.path.dirname(__file__), "..")
        monkeypatch.chdir(tmp_path)
        shutil.copytree(os.path.join(repo, "workloads"),
                        tmp_path / "workloads")
        with patch.object(sys, "argv",
                          ["cleanup_epics.py", "--workload", "no-such",
                           "RHAISTRAT-1"]):
            with pytest.raises(SystemExit) as e:
                ce.main()
        assert e.value.code == 2
        assert "workload resolution failed" in capsys.readouterr().err


class TestJql:
    def test_search_filters_by_target_project_type_and_label(self):
        target = {"project": "MYSUB", "issue_type": "Story",
                  "created_label": "custom-created",
                  "processed_label": "x", "id_pattern": "y"}
        out = {}
        import urllib.parse as up

        def fake_call(server, path, user, token):
            out["path"] = path
            return {"issues": []}

        import cleanup_epics
        monkeypatched = cleanup_epics.api_call_with_retry
        cleanup_epics.api_call_with_retry = fake_call
        try:
            cleanup_epics._find_auto_children("s", "u", "t", "MYPROJ-1",
                                              target)
        finally:
            cleanup_epics.api_call_with_retry = monkeypatched
        jql = up.unquote(out["path"])
        assert 'project = "MYSUB"' in jql
        assert 'issuetype = "Story"' in jql
        assert 'labels = "custom-created"' in jql
        assert "parent = MYPROJ-1" in jql

    def test_jql_values_with_quotes_and_spaces_are_escaped(self):
        """AISDLC-991 WI-11: descriptor-sourced values are JQL string
        literals — a quote or backslash must not change the query's
        shape."""
        import urllib.parse as up
        captured = {}

        def fake_api(server, path, user, token, body=None, method=None):
            captured["path"] = path
            return {"issues": []}

        import cleanup_epics
        target = {"project": 'MY "SUB" 2', "issue_type": "Story Type",
                  "created_label": "weird \"label\\"}
        orig = cleanup_epics.api_call_with_retry
        cleanup_epics.api_call_with_retry = fake_api
        try:
            cleanup_epics._find_auto_children(
                "s", "u", "t", "RHAISTRAT-1", target)
        finally:
            cleanup_epics.api_call_with_retry = orig
        jql = up.unquote(captured["path"])
        assert 'project = "MY \\"SUB\\" 2"' in jql
        assert 'issuetype = "Story Type"' in jql
        assert 'labels = "weird \\"label\\\\"' in jql
