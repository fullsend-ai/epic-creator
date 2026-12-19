"""Workload registry loader for ADR 0166.

Loads workloads/*.yaml, validates against workloads/_schema/workload.schema.json,
rejects duplicate (project, issue_type) bindings (so automatic selection is never
ambiguous), and computes workload + policy content digests for state binding.
"""
# PEP 604 unions (str | pathlib.Path, dict | None) appear in annotations
# only: the future import keeps a Python 3.9 host importing this module
# (and thus the legacy fetch path) alive (jctanner E8).
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re

import yaml
import jsonschema

WORKLOADS_DIR = pathlib.Path("workloads")
STATE_FILE = pathlib.Path("tmp/pipeline-state.yaml")

# Planning keys whose referenced documents are digest-bound individually.
POLICY_KEYS = ("artifact_template", "scoring", "decompose", "review", "revise")


def _digest(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _policy_digest(path: str | pathlib.Path) -> str:
    p = pathlib.Path(path)
    if not p.exists():
        raise ValueError(f"policy not found: {path}")
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _load_defaults(workloads_dir: pathlib.Path) -> dict:
    """Registry-level default values (ADR 0166): data, not code.

    Returns {} when the file is absent — defaults are optional.
    A dict-valued entry defaults a whole block; any other scalar value
    defaults that exact top-level key.
    """
    path = workloads_dir / "_defaults.yaml"
    if not path.exists():
        return {}
    defaults = yaml.safe_load(path.read_text()) or {}
    if not isinstance(defaults, dict):
        raise ValueError(f"invalid registry defaults file: {path}")
    for key, value in defaults.items():
        if not isinstance(value, (dict, str, int, float, bool)):
            raise ValueError(f"invalid registry default for {key}: {value!r}")
    return defaults


def _merge_block_defaults(target: dict, entries: dict) -> None:
    """Merge default entries into one descriptor block, per key.

    Explicit descriptor values always win. A dict-valued default merges
    recursively, so a descriptor overriding one submission label keeps
    the other four. String templates substitute {name} from the same
    block's fields; unknown placeholders stay literal.
    """
    for key, tmpl in entries.items():
        if key in target:
            if isinstance(tmpl, dict) and isinstance(target[key], dict):
                _merge_block_defaults(target[key], tmpl)
            continue
        value = tmpl
        if isinstance(tmpl, str):
            for field, field_value in target.items():
                value = value.replace("{" + field + "}", str(field_value))
        target[key] = value


def _apply_defaults(raw: dict, defaults: dict) -> dict:
    """Fill absent descriptor keys from registry defaults.

    A dict-valued default applies to the same-named block; any other
    value is a default for that exact top-level key. Default values are
    templates: {name} refers to the descriptor's own field of that name
    in the same block — the default id_pattern's {project} derives from
    source.project. Placeholders that name no field (e.g. {key} in
    attachment_template) stay literal and are substituted per issue at
    fetch time.
    """
    for key, tmpl in defaults.items():
        if isinstance(tmpl, dict):
            target = raw.setdefault(key, {})
            if isinstance(target, dict):
                _merge_block_defaults(target, tmpl)
        elif key not in raw:
            raw[key] = tmpl
    return raw


def _load_descriptor(yf, defaults, schema, policies_root):
    """Load, merge, and validate one descriptor file (AISDLC-991 WI-16:
    extracted from load_registry's loop so the registry function is the
    uniqueness fold alone).

    Fills registry defaults, validates against the schema, compiles the
    id_pattern, and attaches the descriptor digest, per-policy digests,
    and the parsed scoring policy. Every failure raises ValueError with
    the workload or file named. Returns the validated data dict.
    """
    raw = yaml.safe_load(yf.read_text()) or {}
    if not isinstance(raw, dict):
        # A malformed or non-mapping descriptor file must fail
        # registry loading with the file named — not surface as an
        # AttributeError from defaults merging (jctanner E5).
        raise ValueError(
            f"workload descriptor {yf} is not a mapping")
    _apply_defaults(raw, defaults)
    data = raw
    jsonschema.validate(data, schema)
    # Compile the effective id_pattern now (qodo #17): a malformed
    # regex must fail registry loading with the workload named —
    # not surface mid-run as an intake-day regex error on the first
    # issue.
    try:
        re.compile(data["source"]["id_pattern"])
    except re.error as e:
        raise ValueError(
            f"workload {data['id']}: id_pattern "
            f"{data['source']['id_pattern']!r} is not a valid regex: {e}")
    wid = data["id"]
    # compute digests
    data["_digest"] = _digest(data)
    # Policy paths are followed as instructions ($POLICY_FILE) —
    # confine them under workloads/policies no matter what the
    # descriptor says (the schema pattern is the first line of
    # defense; this is the second). Containment is validated BEFORE
    # the file is read (AISDLC-991 WI-03): an escaping path is
    # refused without ever opening it, and only a contained-but-
    # missing policy reports "policy not found". One pass over
    # POLICY_KEYS digests every policy and parses the scoring policy
    # (code-enforced thresholds read from there, not duplicated in
    # the descriptor) instead of re-reading the file in a second
    # loop.
    for pk in POLICY_KEYS:
        pp = data.get("planning", {}).get(pk)
        if not pp:
            continue
        resolved = pathlib.Path(pp).resolve()
        if not resolved.is_relative_to(policies_root):
            raise ValueError(
                f"workload {wid}: policy path {pp!r} escapes "
                f"{policies_root}")
        data[f"_digest_{pk}"] = _policy_digest(resolved)
        if pk == "scoring":
            scoring = yaml.safe_load(resolved.read_text()) or {}
            if not isinstance(scoring, dict):
                # A syntactically valid but non-mapping scoring policy
                # must fail registry loading with the workload named
                # (qodo review, AISDLC-991 WI-16) — not surface later as
                # an AttributeError from .get() that escapes the
                # dispatch refusal handler.
                raise ValueError(
                    f"workload {wid}: scoring policy {pp!r} is not a "
                    f"mapping")
            pass_score = scoring.get("pass_score")
            if not isinstance(pass_score, int) or isinstance(pass_score, bool) \
                    or pass_score < 1:
                raise ValueError(
                    f"workload {wid}: scoring pass_score must be a "
                    f"positive integer, got {pass_score!r}")
            data["_scoring"] = scoring
    return data


def load_registry(workloads_dir: pathlib.Path = WORKLOADS_DIR) -> dict:
    """Load and validate the whole workload registry.

    Reads every top-level *.yaml in workloads_dir (skipping _-prefixed
    metadata files), loads each through _load_descriptor, and rejects
    duplicate ids and duplicate (project, issue_type) intake bindings.
    Returns {workload_id: descriptor}.
    """
    workloads_dir = pathlib.Path(workloads_dir)
    schema = json.loads(
        (workloads_dir / "_schema" / "workload.schema.json").read_text())
    defaults = _load_defaults(workloads_dir)
    policies_root = (workloads_dir / "policies").resolve()
    by_id: dict = {}
    bindings: dict = {}
    # Top-level *.yaml only; _-prefixed files (_schema, _defaults) are
    # registry metadata, never descriptors.
    for yf in sorted(p for p in workloads_dir.glob("*.yaml")
                     if not p.name.startswith("_")):
        data = _load_descriptor(yf, defaults, schema, policies_root)
        wid = data["id"]
        if wid in by_id:
            raise ValueError(f"duplicate workload id: {wid}")
        key = (data["source"]["project"], data["source"]["issue_type"])
        if key in bindings:
            raise ValueError(f"duplicate intake binding {key}: {wid} vs {bindings[key]}")
        by_id[wid] = data
        bindings[key] = wid
    if not by_id:
        raise ValueError(f"no workload descriptors in {workloads_dir}")
    return by_id


def read_component_file(path):
    """One component name per line, blank lines ignored; None when the
    file is missing (validation unavailable, not 'no components')."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def load_component_list(declared, legacy_path):
    """Load the canonical component allowlist (AISDLC-991 WI-16).

    Shared by submit.py and check_components.py so both sides of the
    pipeline grade against one list (qodo #18): the review-side check
    must see what submit validates with. `declared` is the bound
    workload's planning.components.file (None keeps the caller's legacy
    default). A declared path must be relative and traversal-free, and
    a declared-but-missing file is a hard error for BOTH callers —
    falling back would silently disable the allowlist under a bound
    workload (round-10 review). The legacy default being missing
    returns None.
    """
    if declared:
        if (os.path.isabs(declared)
                or ".." in declared.replace("\\", "/").split("/")):
            raise SystemExit(
                f"workload components path {declared!r} must be relative")
        if not os.path.exists(declared):
            raise SystemExit(
                f"workload components file {declared!r} does not exist")
        path = declared
    else:
        path = legacy_path
    return read_component_file(path)


def policy_digests(wl: dict) -> dict:
    """Per-policy digests for state binding (ADR 0166).

    Every referenced policy document is bound individually, so changing
    one policy file is caught at a stage boundary even when the
    descriptor itself is unchanged.
    """
    return {pk: wl[f"_digest_{pk}"] for pk in POLICY_KEYS
            if f"_digest_{pk}" in wl}


def select_workload(workload_id: str | None = None,
                    source_issue: dict | None = None,
                    registry: dict | None = None) -> dict:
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


def current_workload(state_file: pathlib.Path = STATE_FILE) -> dict | None:
    """The run's selected workload descriptor (ADR 0166), or None.

    The workload is chosen once — explicitly at init (--workload) or
    from the first fetched ticket's (project, issue_type) — and lives
    in pipeline state; nothing here reads the environment. Resolution
    is fail-closed: a workload that state names but the registry
    cannot resolve stops the run rather than silently running the
    unchecked legacy flow. None (the legacy flow) is returned only
    when nothing ever selected a workload.
    """
    state_file = pathlib.Path(state_file)
    wid = None
    if state_file.exists():
        try:
            state = yaml.safe_load(state_file.read_text()) or {}
        except Exception as e:
            raise SystemExit(
                f"workload: cannot read pipeline state {state_file}: {e}")
        if not isinstance(state, dict):
            raise SystemExit(
                f"workload: pipeline state {state_file} is not a mapping — "
                f"refusing to run unchecked")
        # Remove-the-value downgrade guard (round-10 review): every
        # bound-run protection is keyed on workload_id, so a state that
        # still carries binding evidence without it did not become a
        # legacy run — it lost its keying field, and running unchecked
        # would silently drop intake checks, the content-mode rules, the
        # binding, and the gate for the rest of the run. Evidence is the
        # keys init --workload alone writes; source_digests is NOT
        # evidence (qodo #5): legacy runs record those at FETCH too, so
        # counting them would brick a run that never asked for a
        # workload.
        if not state.get("workload_id") and any(
                state.get(k) for k in ("workload_digest",
                                       "workload_policies")):
            raise SystemExit(
                f"workload: pipeline state {state_file} carries bound-run "
                f"evidence but no workload_id — refusing to run the "
                f"unchecked legacy flow; re-init with --workload or "
                f"restore the state")
        wid = state.get("workload_id")
    if not wid:
        return None
    try:
        registry = load_registry()
    except Exception as e:
        raise SystemExit(
            f"workload: bound workload {wid} cannot be loaded: {e}")
    wl = registry.get(wid)
    if wl is None:
        raise SystemExit(f"workload: {wid} is not in the registry")
    return wl
