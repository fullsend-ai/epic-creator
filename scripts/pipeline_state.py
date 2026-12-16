#!/usr/bin/env python3
"""Pipeline state machine for the thin dispatcher.

Phase tracking, config, and transition logic for epic-decompose.

Usage:
    python3 scripts/pipeline_state.py init [--batch-size N] [--headless]
                                               [--workload <id>]
    python3 scripts/pipeline_state.py get-phase
    python3 scripts/pipeline_state.py set-phase BATCH_START|REPORT
    python3 scripts/pipeline_state.py get-phase-config
    python3 scripts/pipeline_state.py run-phase
    python3 scripts/pipeline_state.py advance [--dry-run]
    python3 scripts/pipeline_state.py set-wave <IDs>
    python3 scripts/pipeline_state.py set key=value ...
    python3 scripts/pipeline_state.py get <key>
    python3 scripts/pipeline_state.py status
    python3 scripts/pipeline_state.py diagnose
"""

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import yaml

# Resolver paths come from the module that owns them, so a change to the
# manifest or artifact location is one edit, not three.
from repository_paths import MANIFEST_PATH, marker_path, request_path, result_path

STATE_FILE = "tmp/pipeline-state.yaml"
REPROCESS_MARKER = "tmp/fetch-reprocess"
WAVE_IDS_FILE = "tmp/pipeline-wave-ids.txt"
DISPATCH_MARKER = "tmp/.dispatch-marker"

MAX_NEXT_ACTION_ITERATIONS = 50


# ---------- YAML block-scalar dumper (scoped) ----------

def _str_representer(dumper, data):
    if '\n' in data:
        return dumper.represent_scalar(
            'tag:yaml.org,2002:str', data, style='|')
    return dumper.represent_scalar('tag:yaml.org,2002:str', data)


class _BlockDumper(yaml.Dumper):
    pass


_BlockDumper.add_representer(str, _str_representer)

# ---------- Phase enum ----------

PHASES = [
    "BATCH_START", "FETCH", "RESOLVE_REPOSITORIES", "DECOMPOSE", "REVIEW_DECOMP",
    "REVISE_DECOMP",
    "RE_REVIEW_CHECK", "RE_REVIEW", "REVISE_CHECK", "RE_REVISE",
    "BATCH_DONE", "ERROR_COLLECT",
    "REPORT", "DONE",
]

# ---------- Phase config ----------

# Extra agent variables passed only when repository mode is on (ADR-0176).
RESOLVER_SKILL_DIR = "skills/repository-resolution"
REPOSITORY_VARS = {
    "REPOSITORY_MODE": "true",
    "SKILL_DIR": RESOLVER_SKILL_DIR,
    "MANIFEST": MANIFEST_PATH,
    "RESULT": result_path("{ID}"),
}

PHASE_CONFIG = {
    "BATCH_START": {"type": "noop"},
    "FETCH": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/fetch-agent.md",
        "ids_file": "tmp/pipeline-active-ids.txt",
        "poll_phase": "fetch",
        "vars": {"ID": "{ID}"},
    },
    # Only reached when EPIC_CREATOR_REPOSITORY_MODE=true (ADR-0176).
    "RESOLVE_REPOSITORIES": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/resolve-agent.md",
        "ids_file": "tmp/pipeline-active-ids.txt",
        "poll_phase": "resolve_repositories",
        "pre_script": "python3 scripts/repository_resolution.py prepare {ID}",
        "vars": {
            "ID": "{ID}",
            "SKILL_DIR": RESOLVER_SKILL_DIR,
            "MANIFEST": MANIFEST_PATH,
            "REQUEST": request_path("{ID}"),
            "RESULT": result_path("{ID}"),
            "COMPLETE_MARKER": marker_path("{ID}"),
        },
    },
    "DECOMPOSE": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/decompose-agent.md",
        "ids_file": "tmp/pipeline-active-ids.txt",
        "poll_phase": "decompose",
        "policy_stage": "decompose",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "REVIEW_DECOMP": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/review-agent.md",
        "ids_file": "tmp/pipeline-active-ids.txt",
        "poll_phase": "review_decomp",
        "policy_stage": "review",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "REVISE_DECOMP": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/revise-agent.md",
        "ids_file": "tmp/pipeline-revise-ids.txt",
        "poll_phase": "revise_decomp",
        "policy_stage": "revise",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "RE_REVIEW_CHECK": {"type": "noop"},
    "RE_REVIEW": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/review-agent.md",
        "ids_file": "tmp/pipeline-revise-ids.txt",
        "poll_phase": "review_decomp",
        "policy_stage": "review",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "REVISE_CHECK": {"type": "noop"},
    "RE_REVISE": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/revise-agent.md",
        "ids_file": "tmp/pipeline-revise-ids.txt",
        "poll_phase": "revise_decomp",
        "policy_stage": "revise",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },

    # --- Batch control + retry ---
    "BATCH_DONE": {"type": "noop"},
    "ERROR_COLLECT": {
        "type": "script",
        "command": "python3 scripts/error_collect.py",
    },

    # --- Terminal ---
    "REPORT": {
        "type": "script",
        "command": ("python3 scripts/generate_run_report.py"
                    " --start-time {start_time}"
                    " --batch-size {batch_size}"),
    },
}

# ---------- State helpers ----------


def _load_state():
    if not os.path.exists(STATE_FILE):
        print(f"State file not found: {STATE_FILE}", file=sys.stderr)
        sys.exit(1)
    with open(STATE_FILE) as f:
        return yaml.safe_load(f)


def _save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        yaml.dump(state, f, default_flow_style=False, sort_keys=False)


def _read_ids(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [line.strip() for line in f if line.strip()]


def _write_ids(path, ids):
    os.makedirs(os.path.dirname(path) or "tmp", exist_ok=True)
    with open(path, "w") as f:
        for id_ in ids:
            f.write(f"{id_}\n")


def _copy_ids(src, dst):
    os.makedirs(os.path.dirname(dst) or "tmp", exist_ok=True)
    shutil.copy2(src, dst)


def _reset_revised_flag(decomp_path):
    """Remove ``revised`` key from decomposition frontmatter.

    The revise_decomp completion poller treats *any* non-None value
    (including False) as "completed".  Removing the key forces it back to
    "pending" so the revise agent is actually launched.
    """
    from artifact_utils import read_frontmatter
    data, body = read_frontmatter(decomp_path)
    if data and "revised" in data:
        del data["revised"]
        with open(decomp_path, "w") as f:
            f.write("---\n")
            f.write(yaml.dump(data, default_flow_style=False, sort_keys=False))
            f.write("---\n")
            f.write(body)


def _review_passed(review_path, allow_issues=True, threshold=10):
    """Whether the review approves the decomposition.

    A missing, unreadable, errored or self-contradictory review (pass: true
    with a failing score or a revise recommendation) is not a pass. With
    ``allow_issues=False`` the pass must also list no issues (a clean pass).

    The pass-score threshold defaults to the legacy 10; callers pass the
    bound workload's gate (ADR 0166) so routing, re-review and the
    submission gate share one value — the same source as
    ``_gate_pass_score``.
    """
    from artifact_utils import read_frontmatter
    try:
        data, _ = read_frontmatter(review_path)
    except Exception:
        return False
    score = data.get("score") if data else None
    return bool(data and data.get("pass") is True
                and data.get("recommendation") == "accept"
                and isinstance(score, int) and score >= threshold
                and not data.get("error")
                and (allow_issues or not data.get("issues")))


def _run_script(cmd):
    result = subprocess.run(
        cmd, shell=True, capture_output=True, text=True)
    if result.returncode != 0:
        print("Script failed (exit code "
              f"{result.returncode})", file=sys.stderr)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        sys.exit(1)
    return result.stdout.strip()


def _compute_ai_scores(ids_file):
    """Compute AI implementability scores from signal values in epic frontmatter."""
    ids = _read_ids(ids_file)
    if not ids:
        return
    cmd = f"python3 scripts/compute_ai_scores.py {' '.join(ids)}"
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if result.stderr:
        print(result.stderr, file=sys.stderr)


def _verify_run_report(state):
    """Never finish with a run report that contradicts the artifacts.

    The report copies epic_count from the decomposition summary and
    status/score from the review.  If either changed after the REPORT script
    ran (e.g. a late revise or re-review write), regenerate the report;
    the generator re-validates and exits non-zero if it still disagrees.
    """
    from generate_run_report import check_report, report_path_for
    ids = _read_ids("tmp/pipeline-all-ids.txt")
    problems = check_report(report_path_for(state["start_time"]), ids)
    if not problems:
        return
    print("REPORT: run report disagrees with the artifacts; regenerating:",
          file=sys.stderr)
    for p in problems:
        print(f"  - {p}", file=sys.stderr)
    _run_script(PHASE_CONFIG["REPORT"]["command"].format_map(state))


def _compute_dag_metrics(ids_file):
    """Recompute epic_count and critical_path_length from the epic files.

    Runs wherever the AI scores are recomputed, so the summary's two DAG
    numbers are derived from the epic files rather than counted by an agent.

    A non-zero exit means some strategy's values could not be computed (no
    epic files or summary, an unreadable file, an epic with no frontmatter, a
    summary that cannot be written, or a dependency cycle); the script names
    each one and leaves its summary unchanged. The transition
    still proceeds, as it does when compute_ai_scores.py fails: those cases
    are decomposition defects, and the review phase that runs next is where
    the pipeline catches them (and revise where it fixes them). Holding the
    transition here would stall the pipeline on exactly the cases it exists
    to repair.
    """
    ids = _read_ids(ids_file)
    if not ids:
        return
    script = os.path.join(os.path.dirname(__file__), "compute_dag_metrics.py")
    result = subprocess.run([sys.executable, script, *ids],
                            capture_output=True, text=True)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    if result.returncode != 0:
        print("WARNING: compute_dag_metrics.py exited "
              f"{result.returncode}: the strategies marked NOT computed above"
              " keep their agent-typed epic_count / critical_path_length",
              file=sys.stderr)


# ---------- Validated-state drift check ----------

MANIFEST_FILE = "tmp/pipeline-manifest.json"
_VALIDATED_DOMAINS = ("artifacts/strat-tasks", "artifacts/epic-tasks",
                      "artifacts/epic-reviews", "artifacts/repo-resolution")


def _hash_ids(ids, artifacts_dir=None):
    """Return {ID: {domain/file: sha256}} for each ID's files.

    Keys are relative to the artifacts root so the same content hashes to
    the same keys whether it lives under artifacts/ or a --artifacts-dir
    tree; absolute-looking prefixes are submit-side business.
    """
    root = artifacts_dir or "artifacts"
    hashes = {}
    for strat_id in ids:
        sid = glob.escape(strat_id)
        entry = {}
        for domain in _VALIDATED_DOMAINS:
            rel = os.path.basename(domain)
            for pattern in (f"{sid}.*", f"{sid}-*"):
                for path in glob.glob(os.path.join(root, rel, pattern)):
                    try:
                        with open(path, "rb") as f:
                            # Key relative to the artifacts root, not the root itself.
                            entry[os.path.join(rel, os.path.basename(path))] = \
                                hashlib.sha256(f.read()).hexdigest()
                    except (FileNotFoundError, IsADirectoryError):
                        pass  # deleted mid-scan: absent, like any deletion
        hashes[strat_id] = entry
    return hashes


def _write_manifest(manifest):
    """Write the manifest atomically.

    Single-writer assumption: no lock — concurrent submit/pipeline runs can
    lose each other's update, surfacing as a false drift block on resume
    (fail-closed). Run submit from the directory the pipeline ran in; the
    manifest lives at tmp/pipeline-manifest.json relative to the cwd.
    """
    os.makedirs(os.path.dirname(MANIFEST_FILE), exist_ok=True)
    tmp = MANIFEST_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    os.replace(tmp, MANIFEST_FILE)


def record_manifest(ids, artifacts_dir=None):
    """Record the consumed IDs' validated state, replacing their old entries."""
    manifest = {}
    if os.path.exists(MANIFEST_FILE):
        with open(MANIFEST_FILE) as f:
            manifest = json.load(f)
    manifest.update(_hash_ids(ids, artifacts_dir))
    _write_manifest(manifest)


def manifest_mismatches(manifest, artifacts_dir=None):
    current = _hash_ids(manifest, artifacts_dir)
    problems = []
    for strat_id, recorded in sorted(manifest.items()):
        now = current[strat_id]
        for path in sorted(set(recorded) | set(now)):
            if path not in now:
                problems.append(f"{path} was deleted")
            elif path not in recorded:
                problems.append(f"{path} was created")
            elif now[path] != recorded[path]:
                problems.append(f"{path} was modified")
    return problems


def strategy_problems(strat_id, artifacts_dir=None, skip_keys=()):
    """Problems for one strategy against the recorded baseline.

    skip_keys: keys exempt from comparison (the file a caller is about to
    rewrite deliberately — it is re-recorded separately).
    """
    if not os.path.exists(MANIFEST_FILE):
        return [f"no validated-state manifest at {MANIFEST_FILE}"]
    try:
        with open(MANIFEST_FILE) as f:
            manifest = json.load(f)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        return [f"validated-state manifest is unreadable: {e}"]
    recorded = manifest.get(strat_id)
    if not isinstance(recorded, dict):
        return [f"strategy {strat_id} is not in the validated-state manifest"]
    current = _hash_ids([strat_id], artifacts_dir)[strat_id]
    problems = []
    for key in sorted(set(recorded) | set(current)):
        if key in skip_keys:
            continue
        if key not in current:
            problems.append(f"{key} was deleted")
        elif key not in recorded:
            problems.append(f"{key} was created")
        elif current[key] != recorded[key]:
            problems.append(f"{key} was modified")
    return problems


def update_manifest_files(strat_id, rel_keys, artifacts_dir=None):
    """Refresh only `rel_keys` in a strategy's manifest entry.

    Called after submit writes a jira_key (the only artifact write submit
    makes): every other recorded file must still match the validated
    baseline; only the named keys are re-hashed. Returns problems ([] on
    success).
    """
    if not os.path.exists(MANIFEST_FILE):
        return [f"no validated-state manifest at {MANIFEST_FILE}"]
    with open(MANIFEST_FILE) as f:
        manifest = json.load(f)
    recorded = manifest.get(strat_id)
    if not isinstance(recorded, dict):
        return [f"strategy {strat_id} is not in the validated-state manifest"]
    for key in rel_keys:
        if key not in recorded:
            return [f"{key} was not in the validated-state manifest"]
    problems = strategy_problems(strat_id, artifacts_dir,
                                  skip_keys=rel_keys)
    if problems:
        return problems
    current = _hash_ids([strat_id], artifacts_dir)[strat_id]
    for key in rel_keys:
        if key not in current:
            return [f"{key} is missing on disk"]
    recorded = dict(recorded)
    for key in rel_keys:
        recorded[key] = current[key]
    manifest[strat_id] = recorded
    _write_manifest(manifest)
    return []


def verify_validated_state():
    """Compare the validated artifact state; returns a list of problems."""
    if not os.path.exists(MANIFEST_FILE):
        ids_file = "tmp/pipeline-all-ids.txt"
        if os.path.exists(ids_file) and not _read_ids(ids_file):
            return []  # zero-strategy run: discovery wrote an empty ids file
        if not os.path.exists(ids_file):
            return [f"{ids_file} is missing: discovery never produced "
                    "this run's IDs file"]
        return [f"no validated-state manifest at {MANIFEST_FILE}"]
    with open(MANIFEST_FILE) as f:
        manifest = json.load(f)
    return manifest_mismatches(manifest)


# ---------- Transition logic ----------

MAIN_SEQUENCE = ["FETCH", "DECOMPOSE", "REVIEW_DECOMP"]
REPOSITORY_SEQUENCE = ["FETCH", "RESOLVE_REPOSITORIES", "DECOMPOSE", "REVIEW_DECOMP"]


def _main_sequence(state):
    return REPOSITORY_SEQUENCE if state.get("repository_mode") else MAIN_SEQUENCE


def _verify_resolutions(dry_run):
    """Verify every active strategy's resolution before decomposition.

    "A check only binds if it runs" (ADR-0176): the pipeline, not the
    resolver, decides whether a result is accepted. Strategies whose result
    fails verification are dropped from this batch; BATCH_DONE then sees no
    decomposition for them and the retry cycle re-resolves them.
    """
    ids = _read_ids("tmp/pipeline-active-ids.txt")
    if dry_run:
        return f"verify {len(ids)} resolutions"
    from repository_resolution import (ResolutionError, SourceError,
                                       epic_artifact_files, verify_strategy)
    try:
        records = [verify_strategy(strat_id) for strat_id in ids]
    except (SourceError, ResolutionError, OSError, ValueError) as e:
        print(f"Repository resolution verification failed: {e}", file=sys.stderr)
        print("Stop the run and report it. This is a configuration or "
              "source failure.", file=sys.stderr)
        # Exit 2 = configuration/source failure, the documented contract;
        # exit 1 is an invalid result, which verification output is not.
        sys.exit(2)
    invalid = [r["strat_id"] for r in records if not r["verified"]]
    for record in records:
        for error in record["errors"]:
            print(f"  {record['strat_id']}: {error}", file=sys.stderr)
    if invalid:
        _write_ids("tmp/pipeline-active-ids.txt",
                   [i for i in ids if i not in invalid])
        # Remove stale decomposition/review artifacts for dropped strategies:
        # BATCH_DONE treats a missing decomposition as an error and routes
        # the strategy to the retry cycle. Without this, artifacts left by
        # a previous run would make a rejected resolution report as a pass.
        # Per-epic files go too: a retry that decomposes into fewer epics
        # must not leave the extras behind to be picked up by the epic
        # globs in check_epics and _scan_epics.
        for strat_id in invalid:
            stale_files = [
                f"artifacts/epic-tasks/{strat_id}-decomposition.md",
                f"artifacts/epic-reviews/{strat_id}-decomp-review.md",
                *epic_artifact_files(strat_id),
            ]
            for stale in stale_files:
                if os.path.exists(stale):
                    os.remove(stale)
                    print(f"  removed stale {stale} (resolution rejected)",
                          file=sys.stderr)
    return f"verified={len(ids) - len(invalid)} invalid={len(invalid)}"


def _sha256_file(path):
    """Plain digest of a bound source file.

    The fingerprint freshness model keeps the strategy file read-only
    after fetch (the old post-label re-anchor that rewrote it — and its
    digest-exclusion chain across review rounds 9-11 — is gone), so the
    binding digest is the whole file, no exclusions: any byte that
    changes after the FETCH boundary refuses resume."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_binding(state, dry_run=False, artifacts_dir="artifacts"):
    """Re-check workload/policy/source digests at every boundary (ADR 0166).

    A run without a bound workload (legacy invocation) has nothing to
    check — the flow guarantee. A failing review is not a binding failure:
    it routes the plan into revise; only submission requires passing
    scores. But a changed descriptor, policy document, or bound source
    refuses resume — a half-done plan is never finished under rules it
    was not built with.
    """
    wid = state.get("workload_id")
    if not wid:
        return True
    try:
        from workload import load_registry, policy_digests
        reg = load_registry()
    except Exception as e:
        print(f"binding check: registry unusable: {e}", file=sys.stderr)
        return False
    wl = reg.get(wid)
    if wl is None:
        print(f"binding check: unknown workload: {wid}", file=sys.stderr)
        return False
    if state.get("workload_digest") != wl.get("_digest"):
        print(f"binding check: descriptor {wid} changed", file=sys.stderr)
        return False
    expected = policy_digests(wl)
    if state.get("workload_policies") != expected:
        # The recorded set must match the workload's exactly: a missing
        # or extra entry is as much a change as an altered digest.
        print("binding check: policy set changed", file=sys.stderr)
        return False
    recorded = state.get("source_digests") or {}
    for sid, dg in recorded.items():
        src = f"{artifacts_dir}/strat-tasks/{sid}.md"
        if not os.path.exists(src) or _sha256_file(src) != dg:
            print(f"binding check: bound source {sid} changed or missing",
                  file=sys.stderr)
            return False
    # A source file that exists for an active ID must have been bound:
    # files cannot appear past the FETCH boundary and ride along unbound.
    # Exemptions: dry runs record nothing by design, and BATCH_START/FETCH
    # are source-producing — sources are not bound until FETCH completes
    # (advance() records them). A same-workload file kept by the purge
    # completes FETCH and is bound at the next boundary. Found by the
    # grounded e2e: a fresh init over leftover artifacts was refused
    # before FETCH could re-bind them.
    if state.get("phase") not in ("BATCH_START", "FETCH"):
        for sid in ([] if dry_run else
                    _read_ids("tmp/pipeline-active-ids.txt")):
            src = f"{artifacts_dir}/strat-tasks/{sid}.md"
            if os.path.exists(src) and sid not in recorded:
                print(f"binding check: unbound source {sid} present",
                      file=sys.stderr)
                return False
    return True


def _valid_issue_id(sid):
    """The IDs files are shared input: every use of an ID in a path
    goes through this, not just the purge."""
    return bool(re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", sid))


def _bound_workload_or_exit(state, legacy_default):
    """Loaded descriptor for the bound workload, shared by every dispatch
    helper (ADR 0166).

    Legacy (no bound workload) resolves to the legacy default literal —
    callers pass the pre-ADR file the legacy flow always used. A bound
    workload that cannot be loaded stops dispatch with one standard
    message instead of per-helper wording drift.
    """
    wid = state.get("workload_id")
    if not wid:
        if callable(legacy_default):
            return legacy_default()
        return legacy_default
    try:
        from workload import load_registry
        wl = load_registry().get(wid)
        if wl is None:
            raise LookupError(wid)
    except Exception:
        raise SystemExit(
            f"dispatch: bound workload {wid} is not loadable from the "
            "registry; refusing to dispatch on defaults")
    return wl


def _policy_file_for(state, stage):
    """Resolve a stage's policy document from the bound workload (ADR 0166).

    The decompose/review/revise prompts are shells: they read $POLICY_FILE,
    which dispatch binds here from the descriptor's planning.<stage>. A run
    without a bound workload gets the legacy workload's policies — same
    files, same words. A bound workload that cannot be resolved stops
    dispatch rather than launching an agent against an unknown policy.
    """
    wid = state.get("workload_id")
    wl = _bound_workload_or_exit(
        state, lambda: {"planning": {
            stage: f"workloads/policies/rhai/v1/{stage}.md"}})
    path = (wl.get("planning") or {}).get(stage)
    if not path:
        raise SystemExit(f"dispatch: workload {wid} has no planning.{stage} policy")
    return path



def _artifact_template_for(state):
    """The artifact-template policy is a bound value alongside
    POLICY_FILE (ADR 0166): layout, naming, and frontmatter tooling
    rules for what the stages write. Legacy default is the legacy
    workload's policy."""
    wid = state.get("workload_id")
    wl = _bound_workload_or_exit(
        state, lambda: {"planning": {
            "artifact_template": "workloads/policies/rhai/v1/artifacts.md"}})
    path = (wl.get("planning") or {}).get("artifact_template")
    if not path:
        raise SystemExit(
            f"dispatch: workload {wid} has no planning.artifact_template")
    return path


def _record_source_digests(state, artifacts_dir="artifacts"):
    """Bind fetched strategy files into state at the FETCH boundary.

    The source revision is whatever FETCH produced for the active IDs;
    a bound source that changes later refuses resume. The digest and
    submission's binding check (check_binding's artifacts_dir) must
    read the same directory; a submit run under a different
    --artifacts-dir fails closed on the mismatch.
    """
    digests = state.setdefault("source_digests", {})
    for sid in _read_ids("tmp/pipeline-active-ids.txt"):
        if not _valid_issue_id(sid):
            continue
        src = os.path.join(artifacts_dir, "strat-tasks", f"{sid}.md")
        if os.path.exists(src):
            digests[sid] = _sha256_file(src)


def _purge_foreign_sources(state, artifacts_dir="artifacts"):
    """Remove strategy files that were not fetched under the bound
    workload (ADR 0166).

    FETCH completion is file existence, so a leftover from an earlier
    run — legacy, or another workload — would skip FETCH entirely and
    be bound without its intake checks ever running. Files carry the
    fetching workload's id in their frontmatter; a mismatch (or a
    legacy file with none) is purged so FETCH re-fetches it under the
    bound workload's door checks. Only bound runs purge.
    """
    wid = state.get("workload_id")
    if not wid:
        return
    from artifact_utils import read_frontmatter
    for sid in _read_ids("tmp/pipeline-active-ids.txt"):
        if not _valid_issue_id(sid):
            # The IDs file is shared input; never let a crafted entry
            # turn the purge into a path traversal.
            print(f"binding purge: refusing non-issue id {sid!r}",
                  file=sys.stderr)
            continue
        src = os.path.join(artifacts_dir, "strat-tasks", f"{sid}.md")
        if not os.path.exists(src):
            continue
        try:
            data, _ = read_frontmatter(src)
        except Exception:
            data = None
        if not data or data.get("workload_id") != wid:
            os.remove(src)
            print(f"  removed stale {src} (fetched under "
                  f"{data.get('workload_id') if data else 'no'} workload)",
                  file=sys.stderr)
            # The strategy's downstream artifacts were produced under
            # the foreign workload too — stale epic files would
            # otherwise ride into this run's submission glob, and the
            # repo-resolution records (request, result, verification,
            # completion marker) would make RESOLVE_REPOSITORIES treat
            # a purged ID as already resolved.
            for pattern in (f"{artifacts_dir}/epic-tasks/{sid}-*.md",
                            f"{artifacts_dir}/epic-reviews/{sid}-*.md",
                            f"{artifacts_dir}/repo-resolution/{sid}-*"):
                for stale in glob.glob(pattern):
                    os.remove(stale)
                    print(f"  removed stale {stale}", file=sys.stderr)


def _gate_pass_score(state):
    """Clean-pass threshold for review routing (ADR 0166): the bound
    workload's scoring policy (pass_score), so routing and the
    submission gate share one value. Legacy default 10."""
    wid = state.get("workload_id")
    if not wid:
        return 10
    try:
        wl = _bound_workload_or_exit(state, None)
    except SystemExit:
        # _bound_workload_or_exit speaks dispatch; routing names itself.
        raise SystemExit(
            f"routing: bound workload {wid} is not loadable from the "
            "registry; refusing to route on a default threshold")
    return (wl.get("_scoring") or {}).get("pass_score", 10)


def advance(state, dry_run=False):
    """Compute and apply the next phase transition.

    Returns (next_phase, summary_line).

    Leaving an agent phase is the moment the pipeline consumes that
    phase's artifacts. After the transition's own writes (scoring,
    revised-flag resets), the validated-state manifest is re-recorded for
    every ID the phase covered, so the check before DONE compares against
    exactly what the pipeline validated.
    """
    # FETCH is the phase that produces the source binding: refresh the
    # digests it just wrote before the boundary check, so a retry that
    # legitimately re-fetched changed content re-binds instead of being
    # rejected as a mid-run change.
    if state["phase"] == "FETCH" and not dry_run:
        _record_source_digests(state)
    if not check_binding(state, dry_run):
        raise SystemExit("binding changed — resume rejected; re-fetch and re-plan")
    phase = state["phase"]
    config = PHASE_CONFIG.get(phase, {})
    consumed = None
    if config.get("type") == "agent" and not dry_run:
        if config.get("ids_file"):
            consumed = _read_ids(config["ids_file"])
    next_phase, summary = _advance_inner(state, dry_run=dry_run)
    if consumed is not None and consumed:
        record_manifest(consumed)
    return next_phase, summary


def _advance_inner(state, dry_run=False):
    """The phase transition itself; called through advance()."""
    phase = state["phase"]

    # --- BATCH_START: reset counters, populate active IDs ---
    if phase == "BATCH_START":
        batch = state.get("batch", 0) + 1
        if not dry_run:
            state["batch"] = batch
            state["revise_cycle"] = 0
            state["no_edit_re_reviewed"] = []
            batch_file = f"tmp/pipeline-batch-{batch}-ids.txt"
            _copy_ids(batch_file, "tmp/pipeline-active-ids.txt")
            _purge_foreign_sources(state)
        return "FETCH", f"BATCH_START → FETCH: batch={batch}"

    # --- Linear main sequence ---
    sequence = _main_sequence(state)
    if phase in sequence[:-1]:
        nxt = sequence[sequence.index(phase) + 1]
        if phase == "DECOMPOSE" and not dry_run:
            _compute_ai_scores("tmp/pipeline-active-ids.txt")
            _compute_dag_metrics("tmp/pipeline-active-ids.txt")
        if phase == "RESOLVE_REPOSITORIES":
            return nxt, f"{phase} → {nxt}: {_verify_resolutions(dry_run)}"
        return nxt, f"{phase} → {nxt}"

    # --- REVIEW_DECOMP → REVISE_DECOMP (skip IDs with a clean pass) ---
    if phase == "REVIEW_DECOMP":
        # Revise unless a clean pass at the workload's gate score;
        # minor issues are still revised.
        revise_ids = []
        for strat_id in _read_ids("tmp/pipeline-active-ids.txt"):
            review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            if not _review_passed(review_path, allow_issues=False,
                                  threshold=_gate_pass_score(state)):
                revise_ids.append(strat_id)
        if not revise_ids:
            return ("BATCH_DONE",
                    "REVIEW_DECOMP → BATCH_DONE: all reviews passed"
                    " with no issues, revise skipped")
        if not dry_run:
            _write_ids("tmp/pipeline-revise-ids.txt", revise_ids)
            # Clear the ``revised`` default so the poller sees IDs as pending.
            # The schema sets revised: false on creation, but the poller
            # treats any non-None value as "completed".
            for strat_id in revise_ids:
                decomp = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
                if os.path.exists(decomp):
                    _reset_revised_flag(decomp)
        return ("REVISE_DECOMP",
                f"REVIEW_DECOMP → REVISE_DECOMP: {len(revise_ids)} to revise")

    # --- REVISE_DECOMP → RE_REVIEW_CHECK ---
    if phase == "REVISE_DECOMP":
        if not dry_run:
            _compute_ai_scores("tmp/pipeline-revise-ids.txt")
            _compute_dag_metrics("tmp/pipeline-revise-ids.txt")
        return "RE_REVIEW_CHECK", "REVISE_DECOMP → RE_REVIEW_CHECK"

    # --- RE_REVIEW_CHECK: revision changed it, or first unchanged failure? ---
    if phase == "RE_REVIEW_CHECK":
        from artifact_utils import read_frontmatter
        check_ids = _read_ids("tmp/pipeline-revise-ids.txt")
        no_edit_done = state.get("no_edit_re_reviewed") or []
        if isinstance(no_edit_done, str):
            # ``pipeline_state.py set`` stores strings: read comma-separated IDs.
            no_edit_done = [s.strip() for s in no_edit_done.split(",")
                            if s.strip()]
        elif not isinstance(no_edit_done, list):
            no_edit_done = []
        re_review_ids = []
        no_edit_ids = []
        for strat_id in check_ids:
            decomp_path = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
            review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            if os.path.exists(decomp_path):
                try:
                    data, _ = read_frontmatter(decomp_path)
                    if not data:
                        continue
                    if data.get("revised"):
                        re_review_ids.append(strat_id)
                    # Re-review a failed review once per batch even when
                    # revision made no changes: the failure may be a reviewer
                    # false negative, and a stale pass: false would block
                    # submission. Repeating it would only re-sample the
                    # reviewer on an identical artifact.
                    elif (strat_id not in no_edit_done
                          and not _review_passed(
                              review_path,
                              threshold=_gate_pass_score(state))):
                        re_review_ids.append(strat_id)
                        no_edit_ids.append(strat_id)
                except Exception:
                    pass
        if not re_review_ids:
            return ("BATCH_DONE",
                    "RE_REVIEW_CHECK → BATCH_DONE: nothing to re-review")
        if not dry_run:
            state["no_edit_re_reviewed"] = no_edit_done + no_edit_ids
            _write_ids("tmp/pipeline-revise-ids.txt", re_review_ids)
            # Delete old review files so the poller can detect fresh reviews
            for strat_id in re_review_ids:
                review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
                if os.path.exists(review_path):
                    os.remove(review_path)
        return ("RE_REVIEW",
                f"RE_REVIEW_CHECK → RE_REVIEW: {len(re_review_ids)} to re-review")

    # --- RE_REVIEW → REVISE_CHECK ---
    if phase == "RE_REVIEW":
        return "REVISE_CHECK", "RE_REVIEW → REVISE_CHECK"

    # --- REVISE_CHECK: only revise again if review fails, with cycle cap ---
    if phase == "REVISE_CHECK":
        revise_ids = _read_ids("tmp/pipeline-revise-ids.txt")
        failing_ids = []
        # The same threshold that gates submission decides whether a
        # re-review passed: otherwise a below-threshold pass exits the
        # revise loop straight into a submission that refuses it.
        threshold = _gate_pass_score(state)
        for strat_id in revise_ids:
            review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            if not _review_passed(review_path, threshold=threshold):
                failing_ids.append(strat_id)
        cycle = state.get("revise_cycle", 0)
        if failing_ids and cycle < 2:
            if not dry_run:
                state["revise_cycle"] = cycle + 1
                _write_ids("tmp/pipeline-revise-ids.txt", failing_ids)
                # Reset revised flag so poller detects new changes
                for strat_id in failing_ids:
                    decomp_path = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
                    if os.path.exists(decomp_path):
                        _reset_revised_flag(decomp_path)
            return ("RE_REVISE",
                    f"REVISE_CHECK → RE_REVISE:"
                    f" failing={len(failing_ids)} cycle={cycle + 1}/2")
        return "BATCH_DONE", "REVISE_CHECK → BATCH_DONE: review passed or cycle cap reached"

    # --- RE_REVISE → RE_REVIEW_CHECK (loop back) ---
    if phase == "RE_REVISE":
        if not dry_run:
            _compute_ai_scores("tmp/pipeline-revise-ids.txt")
            _compute_dag_metrics("tmp/pipeline-revise-ids.txt")
        return "RE_REVIEW_CHECK", "RE_REVISE → RE_REVIEW_CHECK"

    # --- BATCH_DONE decision ---
    if phase == "BATCH_DONE":
        batch = state.get("batch", 0)
        total = state.get("total_batches", 1)
        retry = state.get("retry_cycle", 0)
        active_ids = _read_ids("tmp/pipeline-active-ids.txt")
        batch_stats = f"{len(active_ids)} strategies"
        prefix = "Retry batch" if retry > 0 else "Batch"
        summary = f"{prefix} {batch}/{total} complete: {batch_stats}"
        if batch < total:
            return ("BATCH_START",
                    f"{summary}\nBATCH_DONE → BATCH_START")
        if retry < 1:
            # Check for errors
            all_ids = _read_ids("tmp/pipeline-all-ids.txt")
            error_ids = []
            for strat_id in all_ids:
                review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
                if os.path.exists(review_path):
                    try:
                        from artifact_utils import read_frontmatter
                        data, _ = read_frontmatter(review_path)
                        if data and data.get("error"):
                            error_ids.append(strat_id)
                    except Exception:
                        pass
                decomp_path = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
                if not os.path.exists(decomp_path):
                    error_ids.append(strat_id)
            error_ids = list(dict.fromkeys(error_ids))
            if error_ids:
                return ("ERROR_COLLECT",
                        f"{summary}\nBATCH_DONE → ERROR_COLLECT:"
                        f" errors={len(error_ids)}")
        return "REPORT", f"{summary}\nBATCH_DONE → REPORT"

    # --- ERROR_COLLECT → BATCH_START ---
    if phase == "ERROR_COLLECT":
        retry_ids = _read_ids("tmp/pipeline-retry-ids.txt")
        n = len(retry_ids)
        batch = state.get("total_batches", 0)
        return ("BATCH_START",
                f"ERROR_COLLECT: retry batch {batch} with {n} error IDs\n"
                f"ERROR_COLLECT → BATCH_START")

    # --- REPORT → DONE (with optional announce) ---
    if phase == "REPORT":
        if not dry_run:
            _verify_run_report(state)
            problems = verify_validated_state()
            if problems:
                print("ERROR: late writer detected: the artifacts no longer"
                      " match the state the pipeline validated. DONE is"
                      " blocked.", file=sys.stderr)
                for problem in problems:
                    print(f"  {problem}", file=sys.stderr)
                print("A writer modified validated artifacts after the last"
                      " phase was consumed, or the manifest is stale. Stop"
                      " the run and report it. Do not restore, re-run or"
                      " skip this phase.", file=sys.stderr)
                sys.exit(1)
        if not dry_run and state.get("announce_complete"):
            _run_script("python3 scripts/finish.py")
        return "DONE", "REPORT → DONE"

    print(f"No transition defined for phase: {phase}", file=sys.stderr)
    sys.exit(1)


# ---------- CLI commands ----------


def workload_binding(wid):
    """The four binding keys for a workload id (ADR 0166 selection).

    Shared by init's explicit --workload and the first-fetch
    auto-selection: whatever selects a workload, the run binds the
    same record — id, version, descriptor digest, per-policy digests."""
    from workload import load_registry, policy_digests, select_workload
    wl = select_workload(wid, registry=load_registry())
    return {
        "workload_id": wl["id"],
        "workload_version": wl["version"],
        "workload_digest": wl["_digest"],
        "workload_policies": policy_digests(wl),
    }


def bind_workload(wid):
    """Bind a first-fetch auto-selected workload into an existing run.

    ADR 0166 selection path 3: the ticket's (project, issue_type) names
    the workload. The run is chosen once — a state that already carries
    a workload keeps it (contradictions die in current_workload and the
    door). Stateless invocations (no pipeline state) have nowhere to
    persist and run under their in-memory selection."""
    if not os.path.exists(STATE_FILE):
        return None
    state = _load_state()
    if state.get("workload_id"):
        return state["workload_id"]
    state.update(workload_binding(wid))
    _save_state(state)
    print(f"workload={state['workload_id']} "
          f"digest={state['workload_digest'][:8]} "
          "(selected from the first fetched issue)", file=sys.stderr)
    return state["workload_id"]


def cmd_init(args):
    parser = argparse.ArgumentParser(prog="pipeline_state.py init")
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--announce-complete", action="store_true")
    parser.add_argument("--workload", help="workload descriptor ID (ADR 0166)")
    parser.add_argument("--reprocess", action="store_true",
                        help="let fetch override the workload's skip "
                             "policy (already-processed label / existing "
                             "child epics) for this run")
    opts = parser.parse_args(args)
    # Workload binding (ADR 0166): persist chosen descriptor + digests at init
    workload_state = {}
    if opts.workload:
        try:
            workload_state = workload_binding(opts.workload)
        except Exception as e:
            print(f"workload init failed: {e}", file=sys.stderr)
            sys.exit(2)

    # Feature flag (ADR-0176). Off: resolver.yaml is never read. On: the
    # declared sources are validated and loaded now (or reused when the
    # host pre-script already loaded them), so a broken config or an
    # unfetchable source stops the run before any work starts.
    from repository_resolution import (
        FlagError, SourceError, ensure_sources, repository_mode)
    try:
        repo_mode = repository_mode()
    except FlagError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)  # configuration failure — same contract as verify.py
    manifest = None
    if repo_mode:
        try:
            manifest = ensure_sources()
        except SourceError as e:
            print(f"ERROR [{e.kind}]: repository resolution sources: {e}",
                  file=sys.stderr)
            print("Stop the run and report it. This is a configuration or "
                  "source failure.", file=sys.stderr)
            sys.exit(2)  # configuration/source failure — as verify.py

    os.makedirs("tmp", exist_ok=True)
    for f in glob.glob("tmp/pipeline-batch-*-ids.txt"):
        os.remove(f)
    # A manifest from a previous run would keep this run's DONE drift
    # check anchored to strategies this run never validated (IDs may
    # differ and artifacts legitimately change between runs). The run
    # re-creates one when its first agent phase is consumed.
    for f in (MANIFEST_FILE, MANIFEST_FILE + ".tmp"):
        if os.path.exists(f):
            os.remove(f)
    # An empty ids file is a valid zero-strategy run only when discovery
    # wrote it in this run; a stale one from a previous run must not satisfy
    # REPORT before discovery has run.
    if os.path.exists("tmp/pipeline-all-ids.txt"):
        os.remove("tmp/pipeline-all-ids.txt")
    if os.path.exists(DISPATCH_MARKER):
        os.remove(DISPATCH_MARKER)
    # --reprocess marker: only the run that set it may override the
    # workload's skip policy; a stale marker must not leak into a new run.
    if opts.reprocess:
        with open(REPROCESS_MARKER, "w") as f:
            f.write("run may pass --reprocess to fetch-one\n")
    elif os.path.exists(REPROCESS_MARKER):
        os.remove(REPROCESS_MARKER)
    # Clear stale resolve-completion markers: preparation only runs for
    # strategies whose marker is absent, so a leftover marker would make
    # a changed strategy reuse the previous run's request and result.
    for f in glob.glob(marker_path("*")):
        os.remove(f)
    state = {
        "phase": "INIT",
        "batch": 0,
        "total_batches": 0,
        "headless": opts.headless,
        "announce_complete": opts.announce_complete,
        "batch_size": opts.batch_size,
        "start_time": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "retry_cycle": 0,
        "repository_mode": repo_mode,
    }
    if manifest:
        state["resolution_manifest"] = manifest
    if workload_state:
        state.update(workload_state)
        print(f"workload={workload_state['workload_id']} digest={workload_state['workload_digest'][:8]}", file=sys.stderr)
    _save_state(state)
    print(f"Initialized pipeline state: batch_size={opts.batch_size}"
          f" repository_mode={'on' if repo_mode else 'off'}")


def cmd_get_phase(args):
    state = _load_state()
    print(state["phase"])


def cmd_set_phase(args):
    # Only BATCH_START (the normal start) and REPORT (the zero-strategy
    # shortcut straight after init, with discovery having written an empty
    # IDs file this run). Every other phase is reached through next-action
    # and wait-for-wave, so the checks before DONE cannot be skipped.
    state = _load_state()
    if args in (["BATCH_START"], ["REPORT"]):
        if state.get("phase") != "INIT":
            print(f"set-phase {args[0]} is only valid straight after init,"
                  f" not from phase {state.get('phase')}.", file=sys.stderr)
            sys.exit(1)
    else:
        print("Usage: set-phase BATCH_START | set-phase REPORT\n"
              "set-phase only starts the pipeline (BATCH_START), or, for a\n"
              " zero-strategy run with discovery having written an empty\n"
              " IDs file this run, jumps to REPORT. Every other phase is\n"
              " reached through next-action; phases cannot be skipped.",
              file=sys.stderr)
        sys.exit(1)
    if args == ["REPORT"]:
        ids_file = "tmp/pipeline-all-ids.txt"
        # Discovery must have produced this run's IDs file: an absent file
        # means discovery failed or never ran, and a non-empty one means
        # there are strategies to decompose. init discards any stale
        # file, so an absent file is never a valid zero-strategy result.
        if not os.path.exists(ids_file) or _read_ids(ids_file):
            print(f"set-phase REPORT is only valid for a zero-strategy run:"
                  f" {ids_file} must exist and be empty.",
                  file=sys.stderr)
            sys.exit(1)
    state["phase"] = args[0]
    _save_state(state)
    print(args[0])


def cmd_get_phase_config(args):
    state = _load_state()
    phase = state["phase"]
    config = dict(PHASE_CONFIG.get(phase, {"type": "noop"}))
    config["phase"] = phase
    config.pop("command", None)
    config.pop("pre_script", None)
    config.pop("post_verify", None)
    if config.get("type") == "script":
        config.pop("ids_file", None)
    if config.get("type") == "agent":
        max_concurrent = int(state.get("batch_size", 25))
        n_parallel = len(config.get("parallel", []))
        config["wave_size"] = max(1, max_concurrent // (1 + n_parallel))
    print(yaml.dump(config, default_flow_style=False, sort_keys=False),
          end="")


def cmd_run_phase(args):
    state = _load_state()
    phase = state["phase"]
    config = PHASE_CONFIG.get(phase, {"type": "noop"})
    phase_type = config.get("type", "noop")
    if phase_type != "script":
        print(f"run-phase: phase {phase} is type '{phase_type}', not 'script'",
              file=sys.stderr)
        sys.exit(1)
    cmd = config["command"].format_map(state)
    if config.get("ids_file"):
        ids = _read_ids(config["ids_file"])
        if ids:
            cmd += " " + " ".join(ids)
        else:
            print(f"[run-phase] {phase}: no IDs, skipping")
            with open(DISPATCH_MARKER, "w") as f:
                f.write(phase)
            return
    print(f"[run-phase] {phase}")
    result = subprocess.run(cmd, shell=True)
    if result.returncode != 0:
        sys.exit(result.returncode)
    with open(DISPATCH_MARKER, "w") as f:
        f.write(phase)


def cmd_set_wave(args):
    if not args:
        print("Usage: set-wave ID1 ID2 ...", file=sys.stderr)
        sys.exit(1)
    _write_ids(WAVE_IDS_FILE, args)
    print(f"Wave: {len(args)} IDs")


def cmd_next_action(args):
    from check_decompose_progress import check_id

    state = _load_state()
    phase = state["phase"]

    # Binding before dispatch (qodo #1): POLICY_FILE and the artifact
    # template are resolved from the live registry below; if a policy or
    # descriptor changed while a phase was pending, agents would run one
    # wave under the changed rules before advance() rejects the run.
    # an existing binding is verified first, so a changed run never
    # dispatches at all.
    if state.get("workload_id") and not check_binding(state):
        raise SystemExit(
            "binding changed — dispatch refused; re-fetch and re-plan")

    if phase == "DONE":
        print(yaml.dump({"action": "done", "message": "Pipeline complete"},
                        default_flow_style=False, sort_keys=False), end="")
        return

    if phase not in PHASES:
        print(f"next-action: phase '{phase}' is not dispatchable."
              " Run init and set-phase BATCH_START first.",
              file=sys.stderr)
        sys.exit(1)

    for _ in range(MAX_NEXT_ACTION_ITERATIONS):
        phase = state["phase"]
        config = PHASE_CONFIG.get(phase, {"type": "noop"})
        phase_type = config.get("type", "noop")

        # --- DONE ---
        if phase == "DONE":
            print(yaml.dump(
                {"action": "done", "message": "Pipeline complete"},
                default_flow_style=False, sort_keys=False), end="")
            return

        # --- Noop: advance and loop ---
        if phase_type == "noop":
            next_phase, summary = advance(state)
            state["phase"] = next_phase
            _save_state(state)
            print(summary, file=sys.stderr)
            continue

        # --- Script: check dispatch marker ---
        if phase_type == "script":
            if os.path.exists(DISPATCH_MARKER):
                with open(DISPATCH_MARKER) as f:
                    marker_phase = f.read().strip()
                if marker_phase == phase:
                    os.remove(DISPATCH_MARKER)
                    next_phase, summary = advance(state)
                    state["phase"] = next_phase
                    _save_state(state)
                    print(summary, file=sys.stderr)
                    continue
                else:
                    os.remove(DISPATCH_MARKER)
            print(yaml.dump(
                {"action": "run_script", "phase": phase,
                 "message": f"{phase}: run-phase"},
                default_flow_style=False, sort_keys=False), end="")
            return

        # --- Agent: compute next wave ---
        if phase_type == "agent":
            ids_file = config.get("ids_file", "")
            all_ids = _read_ids(ids_file)
            poll_phase = config.get("poll_phase", "")

            phases_to_check = [poll_phase] if poll_phase else []
            for p in config.get("parallel", []):
                if p.get("poll_phase"):
                    phases_to_check.append(p["poll_phase"])

            remaining = []
            for strat_id in all_ids:
                for pphase in phases_to_check:
                    if check_id(pphase, strat_id) == "pending":
                        remaining.append(strat_id)
                        break

            if not remaining:
                if config.get("post_verify"):
                    _run_script(config["post_verify"])
                next_phase, summary = advance(state)
                state["phase"] = next_phase
                _save_state(state)
                print(summary, file=sys.stderr)
                continue

            max_concurrent = int(state.get("batch_size", 25))
            n_parallel = len(config.get("parallel", []))
            wave_size = max(1, max_concurrent // (1 + n_parallel))

            wave_ids = remaining[:wave_size]
            wave_num = 1 + (len(all_ids) - len(remaining)) // wave_size
            total_waves = max(1, -(-len(all_ids) // wave_size))

            if config.get("pre_script"):
                for strat_id in wave_ids:
                    cmd = config["pre_script"].replace("{ID}", strat_id)
                    _run_script(cmd)

            _write_ids(WAVE_IDS_FILE, wave_ids)

            agents = []
            for strat_id in wave_ids:
                entry = {}
                if config.get("subagent_type"):
                    entry["subagent_type"] = config["subagent_type"]
                entry["prompt_file"] = config["prompt"]
                var_lines = []
                agent_vars = dict(config.get("vars", {}))
                if state.get("repository_mode"):
                    agent_vars.update(config.get("repository_vars", {}))
                if config.get("policy_stage"):
                    agent_vars["POLICY_FILE"] = _policy_file_for(
                        state, config["policy_stage"])
                    agent_vars["ARTIFACT_TEMPLATE"] = _artifact_template_for(
                        state)
                for k, v in agent_vars.items():
                    var_lines.append(
                        f"{k}={v.replace('{ID}', strat_id)}")
                entry["vars"] = "\n".join(var_lines) + "\n"
                agents.append(entry)

                for par in config.get("parallel", []):
                    pentry = {}
                    if par.get("subagent_type"):
                        pentry["subagent_type"] = par["subagent_type"]
                    pentry["prompt_file"] = par["prompt"]
                    pvar_lines = []
                    for k, v in par.get("vars", {}).items():
                        pvar_lines.append(
                            f"{k}={v.replace('{ID}', strat_id)}")
                    pentry["vars"] = "\n".join(pvar_lines) + "\n"
                    agents.append(pentry)

            msg = (f"{phase}: wave {wave_num}/{total_waves}"
                   f" ({len(wave_ids)} IDs)")
            output = {
                "action": "launch_wave",
                "phase": phase,
                "message": msg,
                "agents": agents,
            }
            print(yaml.dump(output, Dumper=_BlockDumper,
                            default_flow_style=False, sort_keys=False),
                  end="")
            return

    print(f"next-action: exceeded {MAX_NEXT_ACTION_ITERATIONS} iterations"
          f" at phase {state['phase']}", file=sys.stderr)
    sys.exit(1)


def cmd_wait_for_wave(args):
    if not os.path.exists(WAVE_IDS_FILE):
        print("wait-for-wave: no wave file found"
              f" ({WAVE_IDS_FILE}). Run next-action first.",
              file=sys.stderr)
        sys.exit(1)

    wave_ids = _read_ids(WAVE_IDS_FILE)
    if not wave_ids:
        print("wait-for-wave: wave file is empty."
              " All agents may already be complete.",
              file=sys.stderr)
        return

    state = _load_state()
    phase = state["phase"]
    config = PHASE_CONFIG.get(phase, {"type": "noop"})

    poll_phase = config.get("poll_phase")
    if not poll_phase:
        print(f"wait-for-wave: phase {phase} has no poll_phase",
              file=sys.stderr)
        sys.exit(1)

    cmd_parts = [
        sys.executable,
        os.path.join(os.path.dirname(__file__),
                     "check_decompose_progress.py"),
        "--wait",
        "--max-wait", "90",
        "--phase", poll_phase,
    ]
    for p in config.get("parallel", []):
        if p.get("poll_phase"):
            cmd_parts.extend(["--also-phase", p["poll_phase"]])
    if not state.get("headless", True):
        cmd_parts.append("--fast-poll")
    cmd_parts.extend(["--id-file", WAVE_IDS_FILE])

    result = subprocess.run(cmd_parts)
    if result.returncode == 0:
        return
    if result.returncode == 3:
        print("Re-run: python3 scripts/pipeline_state.py wait-for-wave")
        sys.exit(3)
    print(f"wait-for-wave: check_decompose_progress.py exited with"
          f" code {result.returncode}", file=sys.stderr)
    sys.exit(result.returncode)


def _check_agent_phase_complete(config):
    ids_file = config.get("ids_file")
    poll_phase = config.get("poll_phase")
    if not ids_file or not poll_phase:
        return True
    ids = _read_ids(ids_file)
    if not ids:
        return True
    from check_decompose_progress import check_id
    phases_to_check = [poll_phase]
    for p in config.get("parallel", []):
        if p.get("poll_phase"):
            phases_to_check.append(p["poll_phase"])
    for phase in phases_to_check:
        for strat_id in ids:
            if check_id(phase, strat_id) == "pending":
                return False
    return True


def cmd_advance(args):
    dry_run = "--dry-run" in args
    state = _load_state()
    phase = state["phase"]
    config = PHASE_CONFIG.get(phase, {"type": "noop"})
    phase_type = config.get("type", "noop")
    if phase_type == "script" and not dry_run:
        if not os.path.exists(DISPATCH_MARKER):
            print(f"advance: script phase {phase} was not dispatched."
                  " Run: python3 scripts/pipeline_state.py next-action",
                  file=sys.stderr)
            sys.exit(1)
        with open(DISPATCH_MARKER) as f:
            marker_phase = f.read().strip()
        os.remove(DISPATCH_MARKER)
        if marker_phase != phase:
            print(f"advance: dispatch marker is for {marker_phase},"
                  f" not current phase {phase}", file=sys.stderr)
            sys.exit(1)
    if phase_type == "agent" and not dry_run:
        if not _check_agent_phase_complete(config):
            print(f"advance: agent phase {phase} has pending agents."
                  f" Run: python3 scripts/pipeline_state.py"
                  f" wait-for-wave",
                  file=sys.stderr)
            sys.exit(1)
    next_phase, summary = advance(state, dry_run=dry_run)
    if not dry_run:
        state["phase"] = next_phase
        _save_state(state)
    print(summary)


def cmd_set(args):
    if not args:
        print("Usage: set key=value ...", file=sys.stderr)
        sys.exit(1)
    state = _load_state()
    for arg in args:
        if "=" not in arg:
            print(f"Invalid key=value: {arg}", file=sys.stderr)
            sys.exit(1)
        k, v = arg.split("=", 1)
        if v.isdigit():
            v = int(v)
        elif v.lower() in ("true", "false"):
            v = v.lower() == "true"
        if k == "phase":
            print("set: the phase key cannot be set directly; use "
                  "next-action or set-phase BATCH_START", file=sys.stderr)
            sys.exit(1)
        state[k] = v
    _save_state(state)


def cmd_get(args):
    if not args:
        print("Usage: get <key>", file=sys.stderr)
        sys.exit(1)
    state = _load_state()
    val = state.get(args[0])
    if val is None:
        sys.exit(1)
    print(val)


def cmd_status(args):
    state = _load_state()
    print(yaml.dump(state, default_flow_style=False, sort_keys=False),
          end="")


def cmd_diagnose(args):
    state = _load_state()
    phase = state["phase"]
    print(f"Phase: {phase}")
    print(f"Batch: {state.get('batch', 0)}/{state.get('total_batches', 0)}")
    print(f"Revise cycle: {state.get('revise_cycle', 0)}/2")
    print(f"Retry cycle: {state.get('retry_cycle', 0)}/1")

    id_files = [
        "tmp/pipeline-all-ids.txt",
        "tmp/pipeline-active-ids.txt",
        "tmp/pipeline-revise-ids.txt",
        "tmp/pipeline-retry-ids.txt",
    ]
    print("\nID files:")
    for f in id_files:
        if os.path.exists(f):
            ids = _read_ids(f)
            print(f"  {f}: {len(ids)} IDs")
        else:
            print(f"  {f}: (missing)")

    active = _read_ids("tmp/pipeline-active-ids.txt")
    if active:
        missing_strat = []
        missing_decomp = []
        error_ids = []
        for strat_id in active:
            if not os.path.exists(f"artifacts/strat-tasks/{strat_id}.md"):
                missing_strat.append(strat_id)
            decomp = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
            if not os.path.exists(decomp):
                missing_decomp.append(strat_id)
            review = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            if os.path.exists(review):
                try:
                    from artifact_utils import read_frontmatter
                    data, _ = read_frontmatter(review)
                    if data and data.get("error"):
                        error_ids.append(strat_id)
                except Exception:
                    pass
        print(f"\nActive IDs: {len(active)}")
        if missing_strat:
            print(f"  Missing strategy files: {', '.join(missing_strat)}")
        if missing_decomp:
            print(f"  Missing decomposition files: {', '.join(missing_decomp)}")
        if error_ids:
            print(f"  Error IDs: {', '.join(error_ids)}")


DISPATCH_LOOP = """\
Resume the dispatch loop:
  1. python3 scripts/pipeline_state.py next-action
  2. If action == done: exit loop, run teardown
  3. If action == run_script: python3 scripts/pipeline_state.py run-phase, then go to 1
  4. If action == launch_wave:
     a. For each agent in agents: launch blocking Agent in one message (prompt=vars + "\\n\\nRead " + prompt_file + " and follow all instructions exactly.", subagent_type if present)
     b. python3 scripts/pipeline_state.py wait-for-wave (re-run on exit 3), then go to 1"""


def cmd_dispatch_context(args):
    # Workload policy injection (ADR 0166) lives in cmd_next_action,
    # where the launch_wave agent vars are rendered (POLICY_FILE per
    # policy-driven phase, resolved from the bound descriptor).
    if not os.path.exists(STATE_FILE):
        return
    state = _load_state()
    phase = state["phase"]
    if phase not in PHASES:
        print(f"[PIPELINE STATE RECOVERY] Setup in progress (phase: {phase})")
        print("Setup is not yet complete. Re-read SKILL.md"
              " (skills/epic-decompose/SKILL.md) and resume"
              " the setup steps from where you left off.")
        return
    if phase == "DONE":
        print("[PIPELINE STATE RECOVERY] Pipeline complete (phase: DONE)")
        return
    config = PHASE_CONFIG.get(phase, {"type": "noop"})
    phase_type = config.get("type", "noop")
    print(f"[PIPELINE STATE RECOVERY] Current phase: {phase}"
          f" (type: {phase_type})")
    print(f"Batch: {state.get('batch', 0)}/{state.get('total_batches', 0)}")
    print()
    print(DISPATCH_LOOP)


def cmd_post_compact_hook(args):
    if not os.environ.get("EPIC_CREATOR_ENABLE_CONTEXT_HOOK"):
        return
    cmd_dispatch_context(args)


COMMANDS = {
    "init": cmd_init,
    "get-phase": cmd_get_phase,
    "set-phase": cmd_set_phase,
    "get-phase-config": cmd_get_phase_config,
    "run-phase": cmd_run_phase,
    "set-wave": cmd_set_wave,
    "next-action": cmd_next_action,
    "wait-for-wave": cmd_wait_for_wave,
    "advance": cmd_advance,
    "set": cmd_set,
    "get": cmd_get,
    "status": cmd_status,
    "diagnose": cmd_diagnose,
    "dispatch-context": cmd_dispatch_context,
    "post-compact-hook": cmd_post_compact_hook,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(f"Commands: {', '.join(COMMANDS)}", file=sys.stderr)
        sys.exit(1)
    COMMANDS[sys.argv[1]](sys.argv[2:])
