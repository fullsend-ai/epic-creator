#!/usr/bin/env python3
"""Pipeline state machine for the thin dispatcher.

Phase tracking, config, and transition logic for epic-decompose.

Usage:
    python3 scripts/pipeline_state.py init [--batch-size N] [--headless]
    python3 scripts/pipeline_state.py get-phase
    python3 scripts/pipeline_state.py set-phase BATCH_START
    python3 scripts/pipeline_state.py set-phase REPORT   # zero-strategy runs only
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
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone

import yaml

# Resolver paths come from the module that owns them, so a change to the
# manifest or artifact location is one edit, not three.
from repository_paths import (MANIFEST_PATH, RESOLUTION_DIR, marker_path,
                              request_path, result_path)

STATE_FILE = "tmp/pipeline-state.yaml"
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
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "REVIEW_DECOMP": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/review-agent.md",
        "ids_file": "tmp/pipeline-active-ids.txt",
        "poll_phase": "review_decomp",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "REVISE_DECOMP": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/revise-agent.md",
        "ids_file": "tmp/pipeline-revise-ids.txt",
        "poll_phase": "revise_decomp",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "RE_REVIEW_CHECK": {"type": "noop"},
    "RE_REVIEW": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/review-agent.md",
        "ids_file": "tmp/pipeline-revise-ids.txt",
        "poll_phase": "review_decomp",
        "vars": {"ID": "{ID}"},
        "repository_vars": REPOSITORY_VARS,
    },
    "REVISE_CHECK": {"type": "noop"},
    "RE_REVISE": {
        "type": "agent",
        "prompt": "skills/epic-decompose/prompts/revise-agent.md",
        "ids_file": "tmp/pipeline-revise-ids.txt",
        "poll_phase": "revise_decomp",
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


def _review_passed(review_path, allow_issues=True):
    """Whether the review approves the decomposition.

    A missing, unreadable, errored or self-contradictory review (pass: true
    with a failing score or a revise recommendation) is not a pass. With
    ``allow_issues=False`` the pass must also list no issues (a clean pass).
    """
    from artifact_utils import read_frontmatter
    try:
        data, _ = read_frontmatter(review_path)
    except Exception:
        return False
    score = data.get("score") if data else None
    return bool(data and data.get("pass") is True
                and data.get("recommendation") == "accept"
                and isinstance(score, int) and score >= 10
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


# ---------- Validated-state integrity ----------
#
# Completion is a marker file, not a process exit, so a subagent can keep
# writing after the pipeline has consumed its artifacts. The dispatcher
# TaskStops wave agents at consumption (SKILL.md); this is the backstop that
# makes a failure of that layer visible instead of silently published:
# record what was validated, compare before DONE, seal on exit. A backstop
# against accidental late writes, not a security boundary — and there is
# deliberately no restore: a detected late writer fails the run.

STATE_MANIFEST_FILE = "tmp/pipeline-manifest.json"
VALIDATED_DOMAINS = ("artifacts/strat-tasks", "artifacts/epic-tasks",
                     "artifacts/epic-reviews", RESOLUTION_DIR)
# Seal strips owner write only: every unsealer (init, BATCH_START, submit,
# post-epic-creator.sh) restores S_IWUSR, so clearing group/other bits here
# would destroy permissions no path can bring back.
_WRITE_BITS = stat.S_IWUSR


def _hash_ids(ids):
    """Return {ID: {path: sha256}} for each ID's files in the validated domains."""
    hashes = {}
    for strat_id in ids:
        sid = glob.escape(strat_id)
        entry = {}
        for domain in VALIDATED_DOMAINS:
            for pattern in (f"{sid}.*", f"{sid}-*"):
                for path in glob.glob(os.path.join(domain, pattern)):
                    try:
                        with open(path, "rb") as f:
                            entry[path] = hashlib.sha256(f.read()).hexdigest()
                    except (FileNotFoundError, IsADirectoryError):
                        pass  # deleted mid-scan: absent, like any deletion
        hashes[strat_id] = entry
    return hashes


def _record_manifest(ids):
    """Record the consumed IDs' validated state, replacing their old entries.

    Known limit of the backstop: the baseline is replaced for every
    validated domain each time an agent phase is consumed, so a late write
    that lands between two consumptions (e.g. after DECOMPOSE and before
    REVIEW_DECOMP is consumed) becomes the new baseline, and a deleted epic
    also passes the null-score check. The backstop covers late writes after
    the last consumed phase. Per-phase tracking is a deliberate omission.
    """
    manifest = {}
    if os.path.exists(STATE_MANIFEST_FILE):
        with open(STATE_MANIFEST_FILE) as f:
            manifest = json.load(f)
    manifest.update(_hash_ids(ids))
    os.makedirs(os.path.dirname(STATE_MANIFEST_FILE), exist_ok=True)
    tmp = STATE_MANIFEST_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    os.replace(tmp, STATE_MANIFEST_FILE)


def _manifest_mismatches(manifest):
    current = _hash_ids(manifest)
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


def _null_score_epics(ids):
    """Epics that carry a signal block but a null score or class.

    Mirrors compute_ai_scores.py: Investigation epics are scored from an
    investigation_signals dict, every other epic from a non-empty ai_signals
    dict; branch epics ({ID}-BRANCH-<X>-E00N.md) are included.
    """
    from artifact_utils import read_frontmatter
    found = []
    for strat_id in ids:
        sid = glob.escape(strat_id)
        paths = (glob.glob(f"artifacts/epic-tasks/{sid}-E*.md")
                 + glob.glob(f"artifacts/epic-tasks/{sid}-BRANCH-*-E*.md"))
        for path in sorted(paths):
            try:
                data, _ = read_frontmatter(path)
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                continue  # unreadable: the manifest comparison reports changes
            if data.get("type") == "Investigation":
                scored = isinstance(data.get("investigation_signals"), dict)
            else:
                signals = data.get("ai_signals")
                scored = bool(signals) and isinstance(signals, dict)
            if scored and (data.get("ai_implementability_score") is None
                           or data.get("ai_implementability") is None):
                found.append(path)
    return found


def _load_manifest():
    with open(STATE_MANIFEST_FILE) as f:
        return json.load(f)


def _verify_validated_state():
    """Compare, null-score check, compare again. Returns a list of problems."""
    if not os.path.exists(STATE_MANIFEST_FILE):
        if not _read_ids("tmp/pipeline-all-ids.txt"):
            return []  # zero-strategy run: no agent phase, nothing consumed
        return [f"no validated-state manifest at {STATE_MANIFEST_FILE}"]
    manifest = _load_manifest()
    first = _manifest_mismatches(manifest)
    nulls = [f"{path} has a signal block but a null AI implementability"
             " score or class" for path in _null_score_epics(manifest)]
    # A second comparison catches a writer that is active right now.
    second = [f"{p} during verification"
              for p in _manifest_mismatches(manifest) if p not in first]
    return first + nulls + second


def _set_sealed(sealed):
    """Make the validated domains read-only (sealed) or owner-writable again.

    Symlinked domain directories are left alone so chmod never reaches
    outside the artifacts tree; only regular files directly inside each
    domain are touched.
    """
    for domain in VALIDATED_DOMAINS:
        if os.path.islink(domain) or not os.path.isdir(domain):
            continue
        if not sealed:
            os.chmod(domain, os.stat(domain).st_mode | stat.S_IWUSR)
        with os.scandir(domain) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                mode = entry.stat(follow_symlinks=False).st_mode
                os.chmod(entry.path, (mode & ~_WRITE_BITS) if sealed
                         else (mode | stat.S_IWUSR))
        if sealed:
            os.chmod(domain, os.stat(domain).st_mode & ~_WRITE_BITS)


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


def advance(state, dry_run=False):
    """Compute and apply the next phase transition.

    Returns (next_phase, summary_line).

    Leaving an agent phase is the moment the pipeline consumes that phase's
    artifacts. After the transition's own writes (scoring, revised-flag
    resets, rejected-resolution cleanup), the validated-state manifest is
    re-recorded for every ID the phase covered, so the check before DONE
    compares against exactly what the pipeline validated.
    """
    config = PHASE_CONFIG.get(state["phase"], {})
    consumed = None
    if config.get("type") == "agent" and not dry_run:
        consumed = _read_ids(config["ids_file"])
    next_phase, summary = _transition(state, dry_run)
    if consumed is not None:
        _record_manifest(consumed)
    return next_phase, summary


def _transition(state, dry_run):
    phase = state["phase"]

    # --- BATCH_START: reset counters, populate active IDs ---
    if phase == "BATCH_START":
        batch = state.get("batch", 0) + 1
        if not dry_run:
            _set_sealed(False)
            state["batch"] = batch
            state["revise_cycle"] = 0
            state["no_edit_re_reviewed"] = []
            batch_file = f"tmp/pipeline-batch-{batch}-ids.txt"
            _copy_ids(batch_file, "tmp/pipeline-active-ids.txt")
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
        # Revise unless a clean pass; minor issues are still revised.
        revise_ids = []
        for strat_id in _read_ids("tmp/pipeline-active-ids.txt"):
            review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            if not _review_passed(review_path, allow_issues=False):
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
                          and not _review_passed(review_path)):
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
        for strat_id in revise_ids:
            review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            if not _review_passed(review_path):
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

    # --- REPORT → DONE: verify the validated state, seal, announce ---
    if phase == "REPORT":
        if not dry_run:
            _verify_run_report(state)
            problems = _verify_validated_state()
            sealed = False
            # A zero-strategy or never-consumed run validated nothing and
            # pins nothing: do not seal files from earlier work.
            validated_nothing = (
                not os.path.exists(STATE_MANIFEST_FILE)
                and not _read_ids("tmp/pipeline-all-ids.txt"))
            if not problems and not validated_nothing:
                _set_sealed(True)
                sealed = True
                # A write landing between the last comparison and the seal
                # went unchecked: compare once more now that it is sealed.
                if os.path.exists(STATE_MANIFEST_FILE):
                    problems = [
                        f"{p} while sealing"
                        for p in _manifest_mismatches(_load_manifest())]
            if problems:
                if sealed:
                    # A failed check must not freeze the tree: match the
                    # first failure path, which leaves it writable.
                    _set_sealed(False)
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
            if state.get("announce_complete"):
                _run_script("python3 scripts/finish.py")
        return "DONE", "REPORT → DONE"

    print(f"No transition defined for phase: {phase}", file=sys.stderr)
    sys.exit(1)


# ---------- CLI commands ----------


def cmd_init(args):
    parser = argparse.ArgumentParser(prog="pipeline_state.py init")
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--announce-complete", action="store_true")
    opts = parser.parse_args(args)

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
    # A previous run's DONE sealed the validated domains read-only.
    _set_sealed(False)
    for f in glob.glob("tmp/pipeline-batch-*-ids.txt"):
        os.remove(f)
    # An empty ids file is a valid zero-strategy run only when discovery
    # wrote it in this run; a stale one from a previous run must not satisfy
    # REPORT before discovery has run.
    for f in ("tmp/pipeline-all-ids.txt", DISPATCH_MARKER,
              STATE_MANIFEST_FILE):
        if os.path.exists(f):
            os.remove(f)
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
    _save_state(state)
    print(f"Initialized pipeline state: batch_size={opts.batch_size}"
          f" repository_mode={'on' if repo_mode else 'off'}")


def cmd_get_phase(args):
    state = _load_state()
    print(state["phase"])


def cmd_set_phase(args):
    # Two jumps are valid. BATCH_START starts the pipeline. REPORT is the
    # zero-strategy shortcut: only straight after init, and only when
    # discovery wrote an empty IDs file this run (init deletes stale ones).
    # Every other phase is reached through next-action, so no phase (REPORT
    # and the checks before DONE included) can be skipped.
    if args == ["BATCH_START"]:
        state = _load_state()
    elif args == ["REPORT"]:
        state = _load_state()
        ids_file = "tmp/pipeline-all-ids.txt"
        if state.get("phase") != "INIT":
            print("set-phase REPORT is only valid straight after init, not"
                  f" from phase {state.get('phase')}.", file=sys.stderr)
            sys.exit(1)
        if not os.path.exists(ids_file) or _read_ids(ids_file):
            print("set-phase REPORT is only valid for a zero-strategy run:"
                  f" {ids_file} must exist and be empty.", file=sys.stderr)
            sys.exit(1)
    else:
        print("Usage: set-phase BATCH_START | set-phase REPORT\n"
              "set-phase only starts the pipeline (BATCH_START), or, for a"
              " zero-strategy run, jumps to REPORT. Every other phase is"
              " reached through next-action; phases cannot be skipped.",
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
        if arg.split("=", 1)[0] == "phase":
            print("set: the phase key is not settable. Use"
                  " set-phase BATCH_START to start the pipeline; every other"
                  " phase is reached through next-action.", file=sys.stderr)
            sys.exit(1)
    for arg in args:
        k, v = arg.split("=", 1)
        if v.isdigit():
            v = int(v)
        elif v.lower() in ("true", "false"):
            v = v.lower() == "true"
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
     a. For each agent in agents: launch background Agent(prompt=vars + "\\n\\nRead " + prompt_file + " and follow all instructions exactly.", subagent_type if present)
     b. python3 scripts/pipeline_state.py wait-for-wave (re-run on exit 3)
     c. On exit 0: TaskStop every agent of that wave still running, then go to 1
  On any failure: TaskStop every background agent still running, report and stop.
  Never end the session with background agents running."""


def cmd_dispatch_context(args):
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
