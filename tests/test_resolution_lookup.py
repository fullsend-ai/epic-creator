#!/usr/bin/env python3
"""Tests for skills/repository-resolution/scripts/lookup.py — coordinates,
universe, and Phase 1 hints."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "repository-resolution" / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import lookup  # noqa: E402
from lookup import ResolutionError  # noqa: E402

from resolution_fixtures import (  # noqa: E402
    DASHBOARD,
    KSERVE,
    MAPPING,
    UNIVERSE,
    snapshot,
)


class TestCoordinates:
    def test_parse_roundtrip(self):
        assert lookup.parse_repo("github.com/opendatahub-io/odh-dashboard") == \
            ("github.com", "opendatahub-io", "odh-dashboard")

    def test_nested_org(self):
        assert lookup.parse_repo("gitlab.com/group/subgroup/project") == \
            ("gitlab.com", "group/subgroup", "project")

    def test_lowercases_and_strips_git(self):
        server, org, name = lookup.parse_repo("GitHub.com/Org/Repo.Git")
        assert (server, org, name) == ("github.com", "org", "repo")
        assert lookup.repo_str(server, org, name) == "github.com/org/repo"

    def test_url_is_derived_generically(self):
        assert lookup.repo_url("github.com", "Group/SubGroup", "Proj") == \
            "https://github.com/group/subgroup/proj"

    @pytest.mark.parametrize("bad", [
        "opendatahub-io/odh-dashboard",   # no server
        "github.com/odh-dashboard",       # no name
        "not a host/org/name",
        "",
        "github.com/org/../name",
    ], ids=["no-server", "no-name", "spaces", "empty", "dot-segment"])
    def test_bad_coordinate_is_hard_failure(self, bad):
        with pytest.raises(ResolutionError):
            lookup.parse_repo(bad)


class TestUniverse:
    def test_declared_universe_loads(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        assert lookup.load_universe(manifest, root) == set(UNIVERSE)

    def test_no_universe_is_none(self, tmp_path):
        manifest, root = snapshot(tmp_path, universe=None)
        assert lookup.load_universe(manifest, root) is None

    def test_malformed_universe_is_hard_failure(self, tmp_path):
        manifest, root = snapshot(
            tmp_path, universe=[DASHBOARD, "opendatahub-io/odh-dashboard"])
        with pytest.raises(ResolutionError, match="server/org/name"):
            lookup.load_universe(manifest, root)

    def test_universe_must_be_a_list_of_coordinates(self, tmp_path):
        manifest, root = snapshot(tmp_path, universe=["github.com/x/y", 5])
        with pytest.raises(ResolutionError, match="coordinates"):
            lookup.load_universe(manifest, root)


class TestRequest:
    def _request(self, tmp_path, payload):
        path = tmp_path / "request.json"
        path.write_text(json.dumps(payload))
        return path

    def test_accepts_hints(self, tmp_path):
        path = self._request(tmp_path, {"description": "work",
                                        "components": [],
                                        "hints": "broader context"})
        assert lookup.read_request(path)["hints"] == "broader context"

    def test_hints_is_optional(self, tmp_path):
        path = self._request(tmp_path, {"description": "work", "components": []})
        assert "hints" not in lookup.read_request(path)

    def test_hints_must_be_a_string(self, tmp_path):
        path = self._request(tmp_path, {"description": "work", "components": [],
                                        "hints": 5})
        with pytest.raises(ResolutionError, match="hints"):
            lookup.read_request(path)


class TestPhase1:
    def test_no_components_skips(self, tmp_path):
        manifest, root = snapshot(tmp_path, mapping=MAPPING)
        assert lookup.phase1_hints(manifest, root, []) == {"skipped": "no-components"}

    def test_no_mapping_skips(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        assert lookup.phase1_hints(manifest, root, ["AI Core Dashboard"]) == \
            {"skipped": "no-mapping"}

    def test_union_of_mapped_coordinates(self, tmp_path):
        manifest, root = snapshot(tmp_path, mapping=MAPPING)
        result = lookup.phase1_hints(manifest, root,
                                     ["AI Core Dashboard", "Model Serving"])
        assert result == {"hints": sorted([DASHBOARD, KSERVE]),
                          "unmapped_components": []}

    def test_unmapped_component_gives_no_hints(self, tmp_path):
        manifest, root = snapshot(tmp_path, mapping=MAPPING)
        assert lookup.phase1_hints(manifest, root, ["Unknown Team"]) == \
            {"hints": [], "unmapped_components": ["Unknown Team"]}

    def test_stale_mapping_repository_is_dropped(self, tmp_path):
        """Hints are hints: a repository the declared universe does not
        know is dropped (the loader reports it at load); the known
        repository still resolves and the run continues."""
        stale = {"components": {"AI Core Dashboard": [DASHBOARD,
                                                      "github.com/example/gone"],
                                "Retired": ["github.com/example/also-gone"]}}
        manifest, root = snapshot(tmp_path, mapping=stale)
        assert lookup.phase1_hints(manifest, root, ["AI Core Dashboard"]) == \
            {"hints": [DASHBOARD], "unmapped_components": []}
        # A component whose repositories are all stale is unmapped, not
        # mapped to nothing.
        assert lookup.phase1_hints(manifest, root, ["Retired"]) == \
            {"hints": [], "unmapped_components": ["Retired"]}
        assert lookup.stale_mapping_repos(manifest, root) == \
            ["github.com/example/also-gone", "github.com/example/gone"]

    def test_without_universe_nothing_is_stale(self, tmp_path):
        """No declared universe: the repo-real check is not applied, and
        nothing is dropped from the mapping."""
        stale = {"components": {"AI Core Dashboard": [DASHBOARD,
                                                      "github.com/example/gone"]}}
        manifest, root = snapshot(tmp_path, mapping=stale, universe=None)
        assert lookup.phase1_hints(manifest, root, ["AI Core Dashboard"]) == \
            {"hints": sorted([DASHBOARD, "github.com/example/gone"]),
             "unmapped_components": []}
        assert lookup.stale_mapping_repos(manifest, root) == []

    def test_stale_mapping_without_mapping_is_none(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        assert lookup.stale_mapping_repos(manifest, root) is None

    @pytest.mark.parametrize("bad", [
        {"other": {}},
        {"components": {"AI Core Dashboard": []}},
        {"components": {"AI Core Dashboard": 5}},
        ["not", "a", "table"],
    ])
    def test_malformed_mapping_is_hard_failure(self, tmp_path, bad):
        manifest, root = snapshot(tmp_path, mapping=bad)
        with pytest.raises(ResolutionError):
            lookup.phase1_hints(manifest, root, ["AI Core Dashboard"])


class TestCli:
    def test_hints(self, tmp_path, capsys):
        _, root = snapshot(tmp_path, mapping=MAPPING)
        request = tmp_path / "request.json"
        request.write_text(json.dumps({"description": "Add a dashboard page",
                                       "components": ["AI Core Dashboard"]}))
        assert lookup.main(["hints", "--manifest", str(root / "manifest.json"),
                            "--request", str(request)]) == 0
        assert json.loads(capsys.readouterr().out)["hints"] == [DASHBOARD]

    def test_bad_request_exits_nonzero(self, tmp_path, capsys):
        _, root = snapshot(tmp_path)
        request = tmp_path / "request.json"
        request.write_text(json.dumps({"components": ["x"]}))
        assert lookup.main(["hints", "--manifest", str(root / "manifest.json"),
                            "--request", str(request)]) == 2
