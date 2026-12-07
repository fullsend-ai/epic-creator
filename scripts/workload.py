#!/usr/bin/env python3
"""Workload registry loader for ADR 0166.

Loads workloads/*.yaml, validates against workloads/_schema/workload.schema.json,
rejects duplicate (project, issue_type) bindings (so automatic selection is never
ambiguous), and computes workload + policy content digests for state binding.
"""
import hashlib
import json
import pathlib
import re

import yaml
import jsonschema

WORKLOADS_DIR = pathlib.Path("workloads")
SCHEMA_PATH = WORKLOADS_DIR / "_schema" / "workload.schema.json"

# Planning keys whose referenced documents are digest-bound individually.
POLICY_KEYS = ("artifact_template", "scoring", "decompose", "review", "revise")


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _policy_digest(path: str) -> str:
    p = pathlib.Path(path)
    if not p.exists():
        raise ValueError(f"policy not found: {path}")
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_registry(workloads_dir=WORKLOADS_DIR):
    workloads_dir = pathlib.Path(workloads_dir)
    schema = json.loads(SCHEMA_PATH.read_text())
    by_id: dict = {}
    bindings: dict = {}
    for yf in sorted(workloads_dir.glob("*.yaml")):  # top-level only, never _schema
        raw = yaml.safe_load(yf.read_text()) or {}
        # derivable defaults (ADR: for example, id_pattern, attachment_template)
        src = raw.get("source", {})
        if "id_pattern" not in src and "project" in src:
            src["id_pattern"] = f'^{src["project"]}-\\d+$' 
        if "attachment_template" not in src:
            src["attachment_template"] = "{key}-strategy.md"
        raw["source"] = src
        data = raw
        jsonschema.validate(data, schema)
        wid = data["id"]
        if wid in by_id:
            raise ValueError(f"duplicate workload id: {wid}")
        key = (data["source"]["project"], data["source"]["issue_type"])
        if key in bindings:
            raise ValueError(f"duplicate intake binding {key}: {wid} vs {bindings[key]}")
        # compute digests
        data["_digest"] = _digest(data)
        for pk in POLICY_KEYS:
            pp = data.get("planning", {}).get(pk)
            if pp:
                data[f"_digest_{pk}"] = _policy_digest(pp)
        by_id[wid] = data
        bindings[key] = wid
    if not by_id:
        raise ValueError(f"no workload descriptors in {workloads_dir}")
    return by_id


def policy_digests(wl: dict) -> dict:
    """Per-policy digests for state binding (ADR 0166).

    Every referenced policy document is bound individually, so changing
    one policy file is caught at a stage boundary even when the
    descriptor itself is unchanged.
    """
    return {pk: wl[f"_digest_{pk}"] for pk in POLICY_KEYS
            if f"_digest_{pk}" in wl}


def select_workload(workload_id: str | None, source_issue: dict | None = None, registry=None):
    """Choose workload: explicit --workload wins, else auto-select by (project, issue_type)."""
    reg = registry or load_registry()
    if workload_id:
        if workload_id not in reg:
            raise ValueError(f"unknown workload: {workload_id}")
        return reg[workload_id]
    if source_issue:
        proj = source_issue.get("fields", {}).get("project", {}).get("key")
        itype = source_issue.get("fields", {}).get("issuetype", {}).get("name")
        key = (proj, itype)
        for wid, desc in reg.items():
            if (desc["source"]["project"], desc["source"]["issue_type"]) == key:
                return desc
        raise ValueError(f"no workload claims binding {key}")
    raise ValueError("no workload selected: pass --workload or a source issue")
