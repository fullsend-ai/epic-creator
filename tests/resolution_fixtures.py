#!/usr/bin/env python3
"""Shared fixtures for the repository-resolution tests.

Not a test module (no test_ prefix): the manifest/snapshot builders and
architecture documents used by several test files live here so no test
module imports from another test module.
"""
import json

import yaml

MAP_PATH = "architecture/v1/component-map.json"
MAPPING_PATH = "config/rhai/component-repositories.yaml"

COMPONENTS = {
    "odh-dashboard": {"key": "odh-dashboard", "repo_org": "red-hat-data-services",
                      "repo_name": "odh-dashboard",
                      "lineage": ["opendatahub-io/odh-dashboard",
                                  "red-hat-data-services/odh-dashboard"]},
    "kserve": {"key": "kserve", "repo_org": "red-hat-data-services",
               "repo_name": "kserve",
               "lineage": ["kserve/kserve", "opendatahub-io/kserve",
                           "red-hat-data-services/kserve"]},
    "feast": {"key": "feast", "repo_org": "red-hat-data-services",
              "repo_name": "feast",
              "lineage": ["feast-dev/feast", "opendatahub-io/feast",
                          "red-hat-data-services/feast"]},
    "llm-d-async": {"key": "llm-d-async", "repo_org": "red-hat-data-services",
                    "repo_name": "llm-d-async", "lineage": ["llm-d/llm-d-async"]},
    "praxis-policy": {"key": "praxis-policy", "repo_org": "praxis-proxy",
                      "repo_name": "policy"},
    "ai4rag": {"key": "ai4rag", "repo_org": "IBM", "repo_name": "ai4rag"},
    "nested": {"key": "nested", "repo_org": "group/subgroup", "repo_name": "project"},
    "broken": {"key": "broken", "repo_org": "", "repo_name": "x"},
}

MAPPING = {"components": {"AI Core Dashboard": ["odh-dashboard"],
                          "Model Serving": ["kserve", "odh-dashboard"]}}

DASHBOARD_DOC = "architecture/v1/dashboard.md"
DASHBOARD_TEXT = ("# Dashboard\n\nThe ODH Dashboard is the web UI for "
                  "OpenShift AI, built from odh-dashboard.\n")


def snapshot(tmp_path, mapping=None, components=None):
    """Write a manifest plus snapshot files the way sources.py lays them out."""
    root = tmp_path / "sources"
    arch = root / "architecture" / MAP_PATH
    arch.parent.mkdir(parents=True)
    arch.write_text(json.dumps({"meta": {}, "components": components or COMPONENTS}))
    sources = [{"id": "architecture", "role": "architecture",
                "url": "https://github.com/example/arch", "ref": "main",
                "sha": "a" * 40, "paths": ["architecture/v1"],
                "snapshot": "architecture", "files": 1, "content_hash": "x"}]
    if mapping is not None:
        target = root / "mapping" / MAPPING_PATH
        target.parent.mkdir(parents=True)
        target.write_text(yaml.safe_dump(mapping))
        sources.append({"id": "mapping", "role": "mapping", "url": "self",
                        "ref": "HEAD", "sha": "b" * 40, "paths": [MAPPING_PATH],
                        "snapshot": "mapping", "files": 1, "content_hash": "y"})
    manifest = {"version": 1, "group": "test", "config_digest": "z",
                "repository_data": {"source": "architecture", "path": MAP_PATH,
                                    "host": "github.com",
                                    "preferred_org": "opendatahub-io"},
                "sources": sources}
    (root / "manifest.json").write_text(json.dumps(manifest))
    return manifest, root
