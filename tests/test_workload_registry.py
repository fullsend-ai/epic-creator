#!/usr/bin/env python3
"""Registry negative tests (ADR 0166) — the loader's rejection surface.

Every other behavior leans on these guarantees (jctanner round-2, E5 —
the one round-1 blocker still untouched): duplicate workload ids,
duplicate (project, issue_type) intake bindings, malformed or
non-mapping YAML, unknown schema versions, policy path escapes, bad
pass_score values, and invalid id_pattern regexes must all fail
registry loading — never surface mid-run.
"""
import os
from pathlib import Path
import shutil
import sys

import jsonschema
import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from workload import load_registry

REPO = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """A copy of the real registry — tests mutate one file at a time."""
    monkeypatch.chdir(tmp_path)
    shutil.copytree(os.path.join(REPO, "workloads"), tmp_path / "workloads")
    shutil.copytree(os.path.join(REPO, "skills"),
                    tmp_path / "skills")
    return tmp_path


def _load(workdir):
    return load_registry(workdir / "workloads")


def _read(workdir, name):
    return yaml.safe_load(
        (workdir / "workloads" / name).read_text())


def _write(workdir, name, data):
    (workdir / "workloads" / name).write_text(
        yaml.dump(data, default_flow_style=False, sort_keys=False))


class TestValidRegistry:
    def test_real_registry_loads(self, workdir):
        """Positive control: both descriptors load with digests and the
        parsed scoring policy attached."""
        reg = _load(workdir)
        assert {"rhaistrat-strategy", "rhai-initiative"} <= set(reg)
        wl = reg["rhai-initiative"]
        assert wl["_digest"]
        assert wl["_scoring"]["pass_score"] >= 1
        assert "_digest_decompose" in wl

    def test_no_descriptors_rejects(self, tmp_path):
        (tmp_path / "workloads" / "_schema").mkdir(parents=True)
        shutil.copy(
            os.path.join(REPO, "workloads/_schema/workload.schema.json"),
            tmp_path / "workloads" / "_schema" / "workload.schema.json")
        with pytest.raises(ValueError, match="no workload descriptors"):
            load_registry(tmp_path / "workloads")


class TestDuplicateRejection:
    def test_duplicate_workload_id_rejects(self, workdir):
        """Two files claiming one id: automatic selection by id would be
        ambiguous — refuse the whole registry."""
        dup = _read(workdir, "rhaistrat-strategy.yaml")
        dup["id"] = "rhai-initiative"
        # Change the binding too, so only the id collides.
        dup["source"]["project"] = "OTHER"
        _write(workdir, "zz-dup.yaml", dup)
        with pytest.raises(ValueError, match="duplicate workload id: "
                                             "rhai-initiative"):
            _load(workdir)

    def test_duplicate_intake_binding_rejects(self, workdir):
        """Selection path 3 resolves by (project, issue_type): two
        descriptors claiming one pair would make the choice ambiguous —
        refuse the whole registry."""
        dup = _read(workdir, "rhaistrat-strategy.yaml")
        dup["id"] = "zz-dup-binding"
        # project/issue_type already (RHAISTRAT, Feature): the collision.
        _write(workdir, "zz-dup.yaml", dup)
        with pytest.raises(ValueError,
                            match=r"duplicate intake binding "
                                  r"\('RHAISTRAT', 'Feature'\)"):
            _load(workdir)


class TestMalformedDescriptors:
    def test_non_mapping_yaml_rejects(self, workdir):
        """A YAML list (or scalar) where a mapping is required fails
        loading with the file named — not an AttributeError from
        defaults merging."""
        (workdir / "workloads" / "zz-bad.yaml").write_text("- a\n- b\n")
        with pytest.raises(ValueError, match="zz-bad.yaml is not a mapping"):
            _load(workdir)

    def test_unknown_schema_version_rejects(self, workdir):
        data = _read(workdir, "rhai-initiative.yaml")
        data["schema_version"] = 2
        _write(workdir, "rhai-initiative.yaml", data)
        with pytest.raises(jsonschema.ValidationError):
            _load(workdir)

    def test_missing_required_keys_rejects(self, workdir):
        data = _read(workdir, "rhai-initiative.yaml")
        data.pop("submission")
        _write(workdir, "rhai-initiative.yaml", data)
        with pytest.raises(jsonschema.ValidationError):
            _load(workdir)


class TestPolicyPaths:
    def test_policy_path_escape_rejects(self, tmp_path, monkeypatch):
        """Policy paths are followed as instructions ($POLICY_FILE): a
        path that resolves outside workloads/policies — even one that
        exists on disk — must be refused. The schema's pattern is the
        first line of defense; this pins the second (the resolved-path
        check), so the test's schema copy drops the pattern."""
        monkeypatch.chdir(tmp_path)
        wdir = tmp_path / "workloads"
        (wdir / "_schema").mkdir(parents=True)
        (wdir / "_schema" / "workload.schema.json").write_text(
            '{"type": "object"}')
        # The .. chain resolves through real directories, and the
        # escaped-to file must exist: the digest is computed before the
        # confinement check.
        (wdir / "policies" / "rhai" / "v1").mkdir(parents=True)
        (tmp_path / "outside.md").write_text("escaped policy\n")
        (wdir / "escape.yaml").write_text(yaml.dump({
            "id": "escape", "schema_version": 1, "version": 1,
            "source": {"project": "P", "issue_type": "T",
                       "id_pattern": "^P-\\d+$"},
            "submission": {"project": "RHAI"},
            "planning": {"decompose":
                         "workloads/policies/rhai/v1/../../../../outside.md"},
        }))
        with pytest.raises(ValueError, match="escapes"):
            load_registry(wdir)


class TestGroupSkill:
    """ADR 0184: the group skill is digest-bound like a policy and confined
    to skills/."""

    def test_registry_binds_the_group_skill_digest(self, workdir):
        reg = _load(workdir)
        for wid in ("rhai-initiative", "rhaistrat-strategy"):
            assert reg[wid]["group_skill"] == "skills/rhai-group/SKILL.md"
            assert reg[wid]["_digest_group_skill"]

    def test_schema_rejects_a_group_skill_outside_skills(self, workdir):
        data = _read(workdir, "rhai-initiative.yaml")
        data["group_skill"] = "config/resolver.yaml"
        _write(workdir, "rhai-initiative.yaml", data)
        with pytest.raises(jsonschema.ValidationError):
            _load(workdir)

    def test_missing_group_skill_file_rejects(self, workdir):
        (workdir / "skills" / "rhai-group" / "SKILL.md").unlink()
        with pytest.raises(ValueError, match="policy not found"):
            _load(workdir)

    def test_group_skill_path_escape_rejects(self, tmp_path, monkeypatch):
        """Second line of defense (the schema pattern is the first): a path
        that resolves outside skills/ is refused even when it exists."""
        monkeypatch.chdir(tmp_path)
        wdir = tmp_path / "workloads"
        (wdir / "_schema").mkdir(parents=True)
        (wdir / "_schema" / "workload.schema.json").write_text(
            '{"type": "object"}')
        (tmp_path / "skills").mkdir()
        (tmp_path / "outside").mkdir()
        (tmp_path / "outside" / "SKILL.md").write_text("escaped skill\n")
        (wdir / "escape.yaml").write_text(yaml.dump({
            "id": "escape", "schema_version": 1, "version": 1,
            "source": {"project": "P", "issue_type": "T",
                       "id_pattern": "^P-\\d+$"},
            "group_skill": "skills/../outside/SKILL.md",
        }))
        with pytest.raises(ValueError, match="escapes"):
            load_registry(wdir)



class TestGroupSkillAgnostic:
    """Adding a group must require no test edits (the point of ADR 0184):
    whatever group skills the shipped registry's workloads bind are, by
    construction, the ones that must validate."""

    def test_every_bound_group_skill_validates(self, monkeypatch):
        import sys
        # the registry digests the descriptor's relative group_skill path
        # against the cwd, as every run does
        monkeypatch.chdir(REPO)
        sys.path.insert(0, str(Path(REPO) / "skills" / "repository-resolution" / "scripts"))
        import sources
        reg = load_registry(str(Path(REPO) / "workloads"))
        paths = sorted({wl["group_skill"] for wl in reg.values()
                        if wl.get("group_skill")})
        assert paths, "registry binds no group skills"
        for rel in paths:
            skill = Path(REPO) / rel
            # read_config validates against the default schema (consumer
            # override beside the skill, else the shipped one)
            config, raw = sources.read_config(skill)
            assert raw == skill.read_bytes(), f"{rel}: digest must cover the body"

class TestScoringPolicy:
    @pytest.mark.parametrize("bad", [0, -1, "10", 1.5, True, None])
    def test_bad_pass_score_rejects(self, workdir, bad):
        """Code-enforced thresholds read from the scoring policy: a
        non-positive, non-integer, or boolean pass_score is a broken
        gate — refuse at load, not at the first review."""
        p = workdir / "workloads/policies/rhai/v1/scoring.yaml"
        data = yaml.safe_load(p.read_text())
        data["pass_score"] = bad
        p.write_text(yaml.dump(data))
        with pytest.raises(ValueError,
                            match="pass_score must be a positive integer"):
            _load(workdir)

    def test_missing_scoring_file_rejects(self, workdir):
        (workdir / "workloads/policies/rhai/v1/scoring.yaml").unlink()
        with pytest.raises(ValueError, match="policy not found"):
            _load(workdir)


class TestIdPattern:
    def test_invalid_regex_rejects(self, workdir):
        """A malformed id_pattern must fail registry loading with the
        workload named — not surface mid-run as an intake-day regex
        error on the first issue."""
        data = _read(workdir, "rhai-initiative.yaml")
        data["source"]["id_pattern"] = "([bad"
        _write(workdir, "rhai-initiative.yaml", data)
        with pytest.raises(ValueError, match="id_pattern.*not a valid regex"):
            _load(workdir)
