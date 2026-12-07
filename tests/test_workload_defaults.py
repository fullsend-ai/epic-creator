#!/usr/bin/env python3
"""Tests for ADR 0166 registry defaults — values live in
workloads/_defaults.yaml, not in loader code."""
import os
import shutil
import sys

import jsonschema
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from workload import load_registry

REPO = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shutil.copytree(os.path.join(REPO, "workloads"), tmp_path / "workloads")
    return tmp_path


# A minimal descriptor: omits exactly the two defaulted keys.
MINIMAL = """\
schema_version: 1
id: minimal-workload
version: 1
source:
  project: FOO
  issue_type: Feature
  description_fallback: true
  ready_labels: [ready]
  skip_policy: processed-label
  processed_label: done
  handoff_type: rfe-strategy
  identity_fields: [strat_id]
submission:
  project: BAR
  issue_type: Epic
  parent: {relation: parent}
  dependency_link_type: Blocks
  labels:
    created: c
    investigation: i
    implementation_prefix: impl-
    ai_prefix: ai-
    needs_component: nc
planning:
  artifact_template: workloads/policies/rhai/v1/artifacts.md
  scoring: workloads/policies/rhai/v1/scoring.yaml
  decompose: workloads/policies/rhai/v1/decompose.md
  review: workloads/policies/rhai/v1/review.md
  revise: workloads/policies/rhai/v1/revise.md
  components: {project: BAR, file: f.txt}
  review_gate:
    criteria: [X]
    points_per_criterion: 2
    pass_score: 2
    zero_fails: false
"""


def _add_minimal(workdir):
    (workdir / "workloads/minimal-workload.yaml").write_text(MINIMAL)


# The full default set (mirrors workloads/_defaults.yaml) — tests that
# override the file must keep every entry, or the real stripped
# descriptors stop validating.
FULL_DEFAULTS = """\
version: 1
source:
  id_pattern: '^{project}-\\d+$'
  attachment_template: '{key}-strategy.md'
  ready_labels: [strat-creator-human-sign-off, strat-creator-rubric-pass]
  processed_label: epic-creator-auto-decomposed
submission:
  issue_type: Epic
  parent: {relation: parent}
  dependency_link_type: Blocks
  labels:
    created: epic-creator-auto-created
    investigation: epic-creator-investigation
    implementation_prefix: epic-creator-impl-
    ai_prefix: epic-creator-ai-impl-
    needs_component: epic-creator-needs-component
"""


def _write_defaults(workdir, replacements):
    content = FULL_DEFAULTS
    for old, new in replacements.items():
        content = content.replace(old, new)
    (workdir / "workloads/_defaults.yaml").write_text(content)


class TestRegistryDefaults:
    def test_defaults_file_is_not_a_descriptor(self, workdir):
        """_-prefixed files are registry metadata, never workloads."""
        reg = load_registry()
        assert set(reg) == {"rhaistrat-strategy", "rhai-initiative"}

    def test_id_pattern_derives_from_project(self, workdir):
        _add_minimal(workdir)
        reg = load_registry()
        assert reg["minimal-workload"]["source"]["id_pattern"] == "^FOO-\\d+$"

    def test_attachment_template_gets_default(self, workdir):
        _add_minimal(workdir)
        reg = load_registry()
        assert reg["minimal-workload"]["source"]["attachment_template"] == \
            "{key}-strategy.md"

    def test_explicit_values_beat_defaults(self, workdir):
        _add_minimal(workdir)
        p = workdir / "workloads/minimal-workload.yaml"
        p.write_text(p.read_text().replace(
            "  issue_type: Feature\n",
            "  issue_type: Feature\n  id_pattern: '^CUSTOM-\\d+$'\n"))
        reg = load_registry()
        assert reg["minimal-workload"]["source"]["id_pattern"] == "^CUSTOM-\\d+$"

    def test_custom_defaults_file_is_honored(self, workdir):
        _write_defaults(workdir, replacements={
            "attachment_template: '{key}-strategy.md'":
            "attachment_template: '{key}-plan.md'"})
        _add_minimal(workdir)
        reg = load_registry()
        assert reg["minimal-workload"]["source"]["attachment_template"] == \
            "{key}-plan.md"

    def test_key_placeholder_stays_literal(self, workdir):
        """{key} names no source field — substituted per issue at fetch."""
        _add_minimal(workdir)
        reg = load_registry()
        assert "{key}" in reg["minimal-workload"]["source"]["attachment_template"]

    def test_missing_defaults_file_rejects_omitted_keys(self, workdir):
        """Without defaults, omitted required keys fail schema validation."""
        os.remove(workdir / "workloads/_defaults.yaml")
        _add_minimal(workdir)
        with pytest.raises(jsonschema.ValidationError):
            load_registry()

    def test_changed_defaults_change_the_digest(self, workdir):
        """A default is part of the effective descriptor — binding
        catches edits to _defaults.yaml like any other input."""
        _add_minimal(workdir)
        before = load_registry()["minimal-workload"]["_digest"]
        _write_defaults(workdir, {
            "id_pattern: '^{project}-\\d+$'": "id_pattern: '^Z{project}-\\d+$'"})
        after = load_registry()["minimal-workload"]["_digest"]
        assert before != after


# Only identity + workload-owned keys: everything else comes from
# _defaults.yaml. This is what a new workload looks like tomorrow.
TOMORROW = """\
schema_version: 1
id: tomorrows-workload
source:
  project: NEWPROJ
  issue_type: Initiative
  description_fallback: false
  skip_policy: processed-label
  handoff_type: some-handoff
  identity_fields: [strat_id]
submission:
  project: TARGET
planning:
  artifact_template: workloads/policies/rhai/v1/artifacts.md
  scoring: workloads/policies/rhai/v1/scoring.yaml
  decompose: workloads/policies/rhai/v1/decompose.md
  review: workloads/policies/rhai/v1/review.md
  revise: workloads/policies/rhai/v1/revise.md
  components: {project: TARGET, file: f.txt}
  review_gate:
    criteria: [X]
    points_per_criterion: 2
    pass_score: 2
    zero_fails: false
"""


class TestStationDefaults:
    def test_tomorrows_minimal_workload_loads(self, workdir):
        (workdir / "workloads/tomorrows-workload.yaml").write_text(TOMORROW)
        reg = load_registry()
        wl = reg["tomorrows-workload"]
        assert wl["version"] == 1
        assert wl["source"]["id_pattern"] == "^NEWPROJ-\\d+$"
        assert wl["source"]["ready_labels"] == [
            "strat-creator-human-sign-off", "strat-creator-rubric-pass"]
        assert wl["source"]["processed_label"] == "epic-creator-auto-decomposed"
        sub = wl["submission"]
        assert sub["issue_type"] == "Epic"
        assert sub["parent"] == {"relation": "parent"}
        assert sub["dependency_link_type"] == "Blocks"
        assert sub["labels"]["created"] == "epic-creator-auto-created"
        assert sub["labels"]["needs_component"] == "epic-creator-needs-component"

    def test_partial_labels_merge(self, workdir):
        """Overriding one submission label keeps the other four."""
        desc = TOMORROW.replace(
            "submission:\n  project: TARGET\n",
            "submission:\n  project: TARGET\n"
            "  labels:\n    created: my-own-label\n")
        (workdir / "workloads/tomorrows-workload.yaml").write_text(desc)
        reg = load_registry()
        labels = reg["tomorrows-workload"]["submission"]["labels"]
        assert labels["created"] == "my-own-label"
        assert labels["investigation"] == "epic-creator-investigation"
        assert labels["needs_component"] == "epic-creator-needs-component"

    def test_real_workloads_effective_form_unchanged(self, workdir):
        """The stripped descriptors fill to exactly what they used to
        spell out — the authoring surface changed, nothing effective."""
        reg = load_registry()
        for wid in ("rhaistrat-strategy", "rhai-initiative"):
            wl = reg[wid]
            assert wl["version"] == 1
            src = wl["source"]
            assert src["id_pattern"] == "^RHAISTRAT-\\d+$"
            assert src["attachment_template"] == "{key}-strategy.md"
            assert src["ready_labels"] == [
                "strat-creator-human-sign-off", "strat-creator-rubric-pass"]
            assert src["processed_label"] == "epic-creator-auto-decomposed"
            sub = wl["submission"]
            assert sub == {
                "project": "RHAI", "issue_type": "Epic",
                "parent": {"relation": "parent"},
                "dependency_link_type": "Blocks",
                "labels": {
                    "created": "epic-creator-auto-created",
                    "investigation": "epic-creator-investigation",
                    "implementation_prefix": "epic-creator-impl-",
                    "ai_prefix": "epic-creator-ai-impl-",
                    "needs_component": "epic-creator-needs-component",
                },
            }
