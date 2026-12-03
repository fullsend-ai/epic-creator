#!/usr/bin/env python3
"""Tests for skills/repository-resolution/scripts/lookup.py — Phase 1 and details."""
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
    COMPONENTS,
    MAPPING,
    MAP_PATH,
    snapshot,
)


class TestCanonicalUrl:
    @pytest.mark.parametrize("url,expected", [
        ("https://github.com/red-hat-data-services/odh-dashboard",
         "https://github.com/red-hat-data-services/odh-dashboard"),
        ("https://GitHub.com/IBM/AI4RAG.git", "https://github.com/ibm/ai4rag"),
        ("https://github.com/org/name/", "https://github.com/org/name"),
        ("git@github.com:Org/Name.git", "https://github.com/org/name"),
        ("https://gitlab.cee.redhat.com/group/subgroup/project",
         "https://gitlab.cee.redhat.com/group/subgroup/project"),
    ])
    def test_normalizes_variations(self, url, expected):
        assert lookup.normalize_repo_url(url) == expected

    @pytest.mark.parametrize("url", [
        "https://github.com/org/name?x=1",
        "https://github.com/org/name#frag",
        "https://github.com/org/../../other",
        "https://github.com/org/./name",
        "https://github.com//name",
        "https://user:pass@github.com/org/name",
        "https://token@github.com/org/name",
        "https://github.com:8443/org/name",
        "http://github.com/org/name",
        "file:///etc/passwd",
        "https://github.com/name",
        "",
    ])
    def test_rejects_unnormalizable(self, url):
        with pytest.raises(ResolutionError):
            lookup.normalize_repo_url(url)

    def test_canonical_is_lowercase_and_supports_nested_namespace(self):
        assert lookup.canonical_repo_url("GitLab.com", "Group/SubGroup", "Proj") == \
            "https://gitlab.com/group/subgroup/proj"


class TestDetails:
    def test_resolves_keys_to_full_details(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        details = lookup.resolve_details(manifest, root,
                                         ["odh-dashboard", "praxis-policy", "ai4rag"])
        assert details == [
            {"key": "odh-dashboard", "namespace": "opendatahub-io",
             "name": "odh-dashboard",
             "url": "https://github.com/opendatahub-io/odh-dashboard"},
            {"key": "praxis-policy", "namespace": "praxis-proxy", "name": "policy",
             "url": "https://github.com/praxis-proxy/policy"},
            {"key": "ai4rag", "namespace": "ibm", "name": "ai4rag",
             "url": "https://github.com/ibm/ai4rag"},
        ]

    def test_nested_namespace(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        [detail] = lookup.resolve_details(manifest, root, ["nested"])
        assert detail["url"] == "https://github.com/group/subgroup/project"

    def test_unknown_key_is_hard_failure(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        with pytest.raises(ResolutionError, match="not in the repository data"):
            lookup.resolve_details(manifest, root, ["odh-dashboard", "nope"])

    def test_entry_without_namespace_is_hard_failure(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        with pytest.raises(ResolutionError, match="no namespace path or name"):
            lookup.resolve_details(manifest, root, ["broken"])

    def test_missing_repository_data_is_hard_failure(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        (root / "architecture" / MAP_PATH).unlink()
        with pytest.raises(ResolutionError, match="cannot read repository data"):
            lookup.resolve_details(manifest, root, ["odh-dashboard"])


class TestContributionRepository:
    """The published repository is the contribution repo, never the product
    fork (AISDLC-90 kickoff, 2026-11-04): the preferred-org lineage entry
    when one exists, otherwise the lineage origin."""

    def test_preferred_org_level_wins_over_product_fork(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        [detail] = lookup.resolve_details(manifest, root, ["feast"])
        assert detail["namespace"] == "opendatahub-io"
        assert detail["url"] == "https://github.com/opendatahub-io/feast"

    def test_lineage_origin_when_no_preferred_match(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        [detail] = lookup.resolve_details(manifest, root, ["llm-d-async"])
        assert detail["url"] == "https://github.com/llm-d/llm-d-async"

    def test_without_preferred_org_the_origin_wins(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        manifest["repository_data"].pop("preferred_org")
        [detail] = lookup.resolve_details(manifest, root, ["feast"])
        assert detail["url"] == "https://github.com/feast-dev/feast"

    def test_no_lineage_keeps_repo_org(self, tmp_path):
        manifest, root = snapshot(tmp_path)
        [detail] = lookup.resolve_details(manifest, root, ["ai4rag"])
        assert detail["url"] == "https://github.com/ibm/ai4rag"

    @pytest.mark.parametrize(
        "lineage",
        [[], [""], ["no-slash"], [None, 42], "not-a-list"],
        ids=["empty", "blank", "no-slash", "non-strings-only", "not-a-list"])
    def test_degenerate_lineage_falls_back_to_repo_org(self, lineage):
        """A lineage with no usable org/name entry is no lineage at all:
        the component keeps its own repo_org/repo_name."""
        entry = {"key": "k", "repo_org": "o", "repo_name": "n",
                 "lineage": lineage}
        assert lookup._select_repository(entry, "opendatahub-io") == ("o", "n")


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

    def test_union_of_mapped_keys(self, tmp_path):
        manifest, root = snapshot(tmp_path, mapping=MAPPING)
        result = lookup.phase1_hints(manifest, root,
                                     ["AI Core Dashboard", "Model Serving"])
        assert result == {"hints": ["kserve", "odh-dashboard"],
                          "unmapped_components": []}

    def test_unmapped_component_gives_no_hints(self, tmp_path):
        manifest, root = snapshot(tmp_path, mapping=MAPPING)
        assert lookup.phase1_hints(manifest, root, ["Unknown Team"]) == \
            {"hints": [], "unmapped_components": ["Unknown Team"]}

    def test_stale_mapping_key_is_hard_failure(self, tmp_path):
        stale = {"components": {"AI Core Dashboard": ["odh-dashboard", "gone-repo"]}}
        manifest, root = snapshot(tmp_path, mapping=stale)
        with pytest.raises(ResolutionError, match="gone-repo"):
            lookup.phase1_hints(manifest, root, ["AI Core Dashboard"])

    @pytest.mark.parametrize("bad", [
        {"other": {}},
        {"components": {"AI Core Dashboard": []}},
        {"components": {"AI Core Dashboard": "odh-dashboard"}},
        ["not", "a", "table"],
    ])
    def test_malformed_mapping_is_hard_failure(self, tmp_path, bad):
        manifest, root = snapshot(tmp_path, mapping=bad)
        with pytest.raises(ResolutionError):
            lookup.phase1_hints(manifest, root, ["AI Core Dashboard"])


class TestCli:
    def test_hints_and_details(self, tmp_path, capsys):
        _, root = snapshot(tmp_path, mapping=MAPPING)
        request = tmp_path / "request.json"
        request.write_text(json.dumps({"description": "Add a dashboard page",
                                       "components": ["AI Core Dashboard"]}))
        assert lookup.main(["hints", "--manifest", str(root / "manifest.json"),
                            "--request", str(request)]) == 0
        assert json.loads(capsys.readouterr().out)["hints"] == ["odh-dashboard"]

        assert lookup.main(["details", "--manifest", str(root / "manifest.json"),
                            "--keys", "kserve"]) == 0
        assert json.loads(capsys.readouterr().out)[0]["url"] == \
            "https://github.com/opendatahub-io/kserve"

    def test_unknown_key_exits_nonzero(self, tmp_path, capsys):
        _, root = snapshot(tmp_path)
        assert lookup.main(["details", "--manifest", str(root / "manifest.json"),
                            "--keys", "nope"]) == 2
        assert "configuration or source failure" in capsys.readouterr().err

    def test_bad_request_exits_nonzero(self, tmp_path, capsys):
        _, root = snapshot(tmp_path)
        request = tmp_path / "request.json"
        request.write_text(json.dumps({"components": ["x"]}))
        assert lookup.main(["hints", "--manifest", str(root / "manifest.json"),
                            "--request", str(request)]) == 2
