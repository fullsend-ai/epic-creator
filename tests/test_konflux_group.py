"""The konflux configuration group's declaration (ADR-0176).

The group's facts live upstream in konflux-ci/agent-plugins and are fetched
and pinned by the loader; this repository holds only the declaration and the
workload descriptor. These tests check that declaration is well-formed
against the same schemas the loader applies, without fetching anything.
"""
import json
import pathlib

import jsonschema
import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
GROUP = ROOT / "config" / "konflux"
UPSTREAM = "https://github.com/konflux-ci/agent-plugins"


@pytest.fixture(scope="module")
def config():
    return yaml.safe_load((GROUP / "resolver.yaml").read_text())


DESCRIPTOR = GROUP / "workload.konflux-feature.yaml"


@pytest.fixture(scope="module")
def descriptor():
    return yaml.safe_load(DESCRIPTOR.read_text())


class TestResolverConfig:
    def test_validates_against_the_consumer_schema(self, config):
        schema = json.loads(
            (ROOT / "config/_schema/resolver.schema.json").read_text())
        jsonschema.validate(config, schema)

    def test_declares_its_own_group(self, config):
        assert config["group"] == "konflux"

    def test_architecture_source_is_konflux_owned(self, config):
        """ADR-0176: each group points at its own architecture repository."""
        arch = next(s for s in config["sources"] if s["role"] == "architecture")
        assert arch["url"] == UPSTREAM

    def test_no_group_data_is_copied_into_this_repository(self, config):
        """Every source is fetched and pinned by the loader. A `self` source
        here would be a fork of another team's data, drifting silently."""
        assert [s["id"] for s in config["sources"] if s["url"] == "self"] == []
        assert sorted(p.name for p in GROUP.iterdir()) == [
            "README.md", "resolver.yaml", "workload.konflux-feature.yaml"]

    def test_no_release_block(self, config):
        """No versioned release directories in this group, so a release block
        or a {release} token would be meaningless."""
        for source in config["sources"]:
            assert "release" not in source
            assert all("{release}" not in p for p in source["paths"])
        assert "{release}" not in config["repository_data"]["path"]

    @pytest.mark.parametrize("role", ["mapping", "inventory"])
    def test_single_file_roles_declare_exactly_one_path(self, config, role):
        """read_mapping and _inventory both reject a source with more than
        one declared path."""
        source = next((s for s in config["sources"] if s["role"] == role), None)
        assert source is not None
        assert len(source["paths"]) == 1

    def test_repository_data_comes_from_the_architecture_source(self, config):
        """As for the RHAI group: the structured repository data is part of
        the architecture context, not a consumer-side copy."""
        data = config["repository_data"]
        assert data["source"] == "architecture"
        source = next(s for s in config["sources"] if s["id"] == data["source"])
        assert any(data["path"].startswith(p.rstrip("/"))
                   for p in source["paths"])

    def test_repository_url_field_is_omitted_until_one_exists(self, config):
        """KONFLUX has no equivalent of RHAI's customfield_10933 ("URL").
        Omitted deliberately rather than pointed at a wrong field."""
        assert "jira" not in config


class TestWorkloadDescriptor:
    """The descriptor is parked outside workloads/ until the per-epic project
    lookup, the per-workload component fetch and group-aware resolver loading
    exist. These check its intended shape and that it stays inert meanwhile."""

    def test_is_not_in_the_registry(self):
        """In workloads/ it would claim (KONFLUX, Feature) at load, routing
        the first ready-labelled ticket into one-project-per-workload code."""
        assert not (ROOT / "workloads" / "konflux-feature.yaml").exists()
        loadable = {p.name for p in (ROOT / "workloads").glob("*.yaml")
                    if not p.name.startswith("_")}
        assert loadable == {"rhaistrat-strategy.yaml", "rhai-initiative.yaml"}

    def test_says_why_it_is_parked(self):
        head = DESCRIPTOR.read_text()[:2000]
        assert "NOT YET ACTIVE" in head
        assert "workloads/" in head

    def test_schema_does_not_advertise_the_unbuilt_capability(self):
        """The object form of submission.project and the group key go in with
        the lookup that reads them, not before."""
        schema = json.loads(
            (ROOT / "workloads/_schema/workload.schema.json").read_text())
        assert "group" not in schema["properties"]
        project = schema["properties"]["submission"]["properties"]["project"]
        assert project == {"type": "string", "minLength": 1}

    def test_binds_to_the_konflux_group(self, descriptor):
        assert descriptor["group"] == "konflux"

    def test_intake_binding_is_unique(self, descriptor):
        """Two descriptors claiming one (project, issue_type) are rejected at
        load; asserting the pair keeps the reason readable once it is added."""
        others = [yaml.safe_load(p.read_text())
                  for p in (ROOT / "workloads").glob("*.yaml")
                  if not p.name.startswith("_")]
        pair = (descriptor["source"]["project"],
                descriptor["source"]["issue_type"])
        assert pair not in [(o["source"]["project"], o["source"]["issue_type"])
                            for o in others]

    def test_submission_destination_is_resolved_per_work_item(self, descriptor):
        """The group's repositories report into many tracker projects, so the
        destination follows the resolved repository (ADR 0181). No consumer
        implements this yet, which is why the descriptor is parked."""
        project = descriptor["submission"]["project"]
        assert project["from"] == "repository"
        assert project["default"]

    def test_submission_routing_resolves_inside_a_declared_source(
            self, descriptor, config):
        via = descriptor["submission"]["project"]["via"]
        assert not (ROOT / via).exists(), \
            "routing data belongs in the pinned sources, not this repository"
        declared = [p for s in config["sources"] for p in s["paths"]]
        assert any(via.startswith(p.rstrip("/")) for p in declared)

    def test_policies_exist_and_are_confined_to_the_registry(self, descriptor):
        root = (ROOT / "workloads" / "policies").resolve()
        for key in ("artifact_template", "scoring", "decompose", "review",
                    "revise"):
            path = (ROOT / descriptor["planning"][key]).resolve()
            assert path.exists(), key
            assert path.is_relative_to(root), key

    def test_only_the_diverging_policy_is_forked(self, descriptor):
        """decompose.md names the canonical component list by path, so it is
        forked. The rest are identical and group-neutral — referenced, not
        copied, so one edit still serves both workloads."""
        planning = descriptor["planning"]
        assert "policies/konflux/v1/" in planning["decompose"]
        for key in ("artifact_template", "scoring", "review", "revise"):
            assert "policies/rhai/v1/" in planning[key], key

    def test_forked_policy_names_this_group_component_list(self, descriptor):
        text = (ROOT / descriptor["planning"]["decompose"]).read_text()
        assert descriptor["planning"]["components"]["file"] in text
        assert "rhai-components.txt" not in text

    def test_forked_policy_detects_components_the_way_this_group_stores_them(
            self, descriptor):
        """`.context/architecture-context/` is a fixed path whose contents are
        whichever group's corpus was fetched. The rhai policy treats "a
        per-component document exists" as "in platform"; this group keeps one
        ownership file instead, so that test would mark every real repository
        as new and fire the onboarding chain."""
        text = (ROOT / descriptor["planning"]["decompose"]).read_text()
        assert "repo-owners.yaml" in text
        assert "absence of a document means nothing" in text
        assert 'Component is "in platform" if an architecture context file' \
            not in text
