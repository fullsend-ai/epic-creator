"""Per-epic submission destination (fullsend ADR 0181)."""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import submission_project as sp  # noqa: E402

LOOKUP = {"from": "repository", "via": "refs/map.yaml", "default": "KONFLUX"}
TABLE = {"build-service": "STONEBLD", "konflux-ui": "KFLUXUI"}


class TestResolve:
    def test_scalar_gives_every_epic_the_same_project(self):
        assert sp.resolve("RHAI", None) == ("RHAI", "workload")
        assert sp.resolve("RHAI", "anything")[0] == "RHAI"

    def test_lookup_uses_the_resolved_repository(self):
        assert sp.resolve(LOOKUP, "build-service", TABLE)[0] == "STONEBLD"
        assert sp.resolve(LOOKUP, "konflux-ui", TABLE)[0] == "KFLUXUI"

    def test_no_resolved_repository_uses_the_default(self):
        project, why = sp.resolve(LOOKUP, None, TABLE)
        assert project == "KONFLUX"
        assert why.startswith("default")

    def test_unmapped_resolved_repository_refuses(self):
        """The default is not a catch-all for a repository the map misses:
        that would publish an epic to a project nobody chose."""
        with pytest.raises(sp.ProjectResolutionError) as e:
            sp.resolve(LOOKUP, "mystery-repo", TABLE, "E001")
        assert "mystery-repo" in str(e.value)
        assert "E001" in str(e.value)

    def test_no_repository_and_no_default_refuses(self):
        declared = {"from": "repository", "via": "refs/map.yaml"}
        with pytest.raises(sp.ProjectResolutionError):
            sp.resolve(declared, None, TABLE)

    def test_lookup_without_a_loaded_map_refuses(self):
        with pytest.raises(sp.ProjectResolutionError):
            sp.resolve(LOOKUP, "build-service", None)


class TestLoadMap:
    def _write(self, tmp_path, body, where="src/refs"):
        d = tmp_path / where
        d.mkdir(parents=True)
        (d / "map.yaml").write_text(body)
        return tmp_path

    def test_reads_the_map_from_a_source_snapshot(self, tmp_path):
        root = self._write(tmp_path, yaml.safe_dump({"repositories": TABLE}))
        assert sp.load_map({"via": "refs/map.yaml"}, str(root)) == TABLE

    def test_missing_map_refuses(self, tmp_path):
        with pytest.raises(sp.ProjectResolutionError) as e:
            sp.load_map({"via": "refs/map.yaml"}, str(tmp_path))
        assert "not in the loaded sources" in str(e.value)

    @pytest.mark.parametrize("via", ["/etc/passwd", "../outside.yaml"])
    def test_via_must_be_relative_and_traversal_free(self, via, tmp_path):
        with pytest.raises(sp.ProjectResolutionError):
            sp.load_map({"via": via}, str(tmp_path))

    def test_map_without_a_repositories_table_refuses(self, tmp_path):
        root = self._write(tmp_path, yaml.safe_dump({"nope": {}}))
        with pytest.raises(sp.ProjectResolutionError):
            sp.load_map({"via": "refs/map.yaml"}, str(root))

    def test_blank_project_refuses(self, tmp_path):
        root = self._write(tmp_path,
                           yaml.safe_dump({"repositories": {"a": "  "}}))
        with pytest.raises(sp.ProjectResolutionError):
            sp.load_map({"via": "refs/map.yaml"}, str(root))


class TestDestinations:
    def test_distinct_and_sorted(self):
        plan = [{"project": "KFLUXUI"}, {"project": "STONEBLD"},
                {"project": "STONEBLD"}, {}]
        assert sp.destinations(plan) == ["KFLUXUI", "STONEBLD"]
