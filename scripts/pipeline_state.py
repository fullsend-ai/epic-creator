#!/usr/bin/env python3
"""Pipeline state machine for the thin dispatcher.

Phase tracking, config, and transition logic for epic-decompose.

Usage:
    python3 scripts/pipeline_state.py init [--batch-size N] [--headless]
    python3 scripts/pipeline_state.py get-phase
    python3 scripts/pipeline_state.py set-phase BATCH_START | REPORT
    python3 scripts/pipeline_state.py get-phase-config
    python3 scripts/pipeline_state.py run-phase
    python3 scripts/pipeline_state.py advance [--dry-run]
    python3 scripts/pipeline_state.py set total_batches=<M>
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
import time
from datetime import datetime, timezone

import yaml

# Resolver paths come from the module that owns them, so a change to the
# manifest or artifact location is one edit, not three.
from repository_paths import MANIFEST_PATH, marker_path, request_path, result_path

STATE_FILE = "tmp/pipeline-state.yaml"
DISPATCH_MARKER = "tmp/.dispatch-marker"

# Claude Code's own concurrent-subagent ceiling. Waves larger than this are
# rejected by the runtime ("Concurrent subagent limit reached. Do not
# retry"), so wave sizing must respect it (#85).
DEFAULT_SUBAGENT_CAP = 20

# Phases that revisit work an earlier cycle of the SAME run already produced
# (revise / re-review / re-revision). Only these take the phase-entry
# freshness floor: the stale-artifact trust it guards — a passed review or
# revised summary from an earlier cycle read as this cycle's output — only
# arises here. FETCH/DECOMPOSE/REVIEW_DECOMP are re-entered solely by the
# ERROR_COLLECT batch retry, where surviving outputs are absent (pending)
# or error-flagged (error), never silently stale-passes; FETCH inputs are
# also legitimately preloaded before init by the eval harness (#85).
CYCLE_PHASES = {"REVISE_DECOMP", "RE_REVIEW", "RE_REVISE"}

# The only keys ``pipeline_state.py set`` may write (#85). An allowlist,
# not a denylist: every other key in tmp/pipeline-state.yaml is
# state-machine-owned (including keys added later), so a generic write
# fails closed instead of waiting for someone to fence it.
SETTABLE_KEYS = {"total_batches"}

# Dispatch attempts per strategy id within one phase entry (#85): a
# blocking agent that returns without completing keeps its phase pending,
# and relaunching it forever would burn the job until its wall clock runs
# out. Attempts are counted when a wave is EMITTED — the state machine
# never observes whether an emitted agent actually started (a compacted
# or resumed turn can re-offer a wave without a launch), so a resume can
# consume an attempt without a run; the error-row flow below bounds that
# cost. Capped ids are removed from the phase's id file and recorded as
# the review file's error row (the same shape the review agent writes
# for "decomposition summary missing"), so no later phase polls or
# launches them — advancing past an incomplete artifact is never
# allowed — and the run continues to BATCH_DONE, where the existing
# ERROR_COLLECT retry and the report's error rows own recovery (#85).
MAX_LAUNCH_ATTEMPTS = 3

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
    tmp_path = f"{STATE_FILE}.tmp"
    with open(tmp_path, "w") as f:
        yaml.dump(state, f, default_flow_style=False, sort_keys=False)
    os.replace(tmp_path, STATE_FILE)


def _read_ids(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [line.strip() for line in f if line.strip()]


def _write_ids(path, ids):
    os.makedirs(os.path.dirname(path) or "tmp", exist_ok=True)
    # Write tmp + rename so a crash cannot tear the file: readers either see
    # the complete previous list or no list at all (the no-file case recomputes).
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w") as f:
        for id_ in ids:
            f.write(f"{id_}\n")
    os.replace(tmp_path, path)


def _record_cap_stub(strat_id, phase):
    """Write the terminal error review for a capped strategy: recorded the
    same way the review agent records "decomposition summary missing" so
    every consumer (the poller, BATCH_DONE's scan, ERROR_COLLECT's routing,
    build_row's error row) reads it without any signature changes. Stubs
    are written BEFORE the id file is rewritten — see the call site."""
    from artifact_utils import write_frontmatter

    review_path = (f"artifacts/epic-reviews/"
                   f"{strat_id}-decomp-review.md")
    try:
        if os.path.islink(review_path) or os.path.isfile(review_path):
            os.unlink(review_path)
        elif os.path.isdir(review_path):
            shutil.rmtree(review_path)
        write_frontmatter(review_path, {
            "strat_id": strat_id,
            "score": 0,
            "pass": False,
            "recommendation": "revise",
            "error": (f"launch cap: {phase},"
                      f" {MAX_LAUNCH_ATTEMPTS} attempts"
                      " without completing"),
        }, "decomp-review")
    except OSError as exc:
        # A stub-write failure is a systemic failure (permissions,
        # filesystem, path state), not a strategy failure: half-recording
        # the cap and relaunching would loop forever. Stop the run
        # loudly instead; the state is re-derivable on rerun.
        print(f"next-action: could not record the cap"
              f" review for {strat_id}: {exc}. Stop the"
              " run; fix the underlying problem and"
              " rerun.", file=sys.stderr)
        sys.exit(1)


def _quarantine_and_invalidate_summary(strat_id, phase):
    """Summary cleanup for capped IDs — idempotent by construction (the
    quarantine renames the file, the invalidation just sets a flag), so
    both the fresh-cap path and the interrupted-cap recovery can call it."""
    # Quarantine a summary REPORT cannot parse; left in place, build_row
    # raises for every row and the whole batch publishes nothing (#85).
    if _summary_unbuildable(strat_id):
        s_path = (f"artifacts/epic-tasks/"
                  f"{strat_id}-decomposition.md")
        try:
            os.replace(s_path, s_path + ".invalid")
        except OSError as exc:
            print(f"next-action: could not quarantine"
                  f" {s_path}: {exc}. Stop the run; fix"
                  " the underlying problem and rerun.",
                  file=sys.stderr)
            sys.exit(1)
    # A capped revision leaves its decomposition half-edited; the retry
    # must re-decompose from scratch rather than send a partial artifact
    # to review for a verdict it never earned. Drop the completion
    # sentinel so the retry's decompose poll returns pending (#85).
    if phase in ("REVISE_DECOMP", "RE_REVISE"):
        s_path = (f"artifacts/epic-tasks/"
                  f"{strat_id}-decomposition.md")
        if os.path.exists(s_path):
            try:
                _invalidate_summary(s_path)
            except Exception as exc:
                print(f"next-action: could not invalidate the"
                      f" capped revision for {strat_id}:"
                      f" {exc}. Stop the run; fix the"
                      " underlying problem and rerun.",
                      file=sys.stderr)
                sys.exit(1)


def _invalidate_summary(s_path):
    """Clear ``decompose_complete`` on a (possibly incomplete) summary
    frontmatter without schema validation: the whole point is to flip the
    sentinel on a file whose frontmatter the agent never finished, so
    full-document validation must not be in the way. Same round-trip
    conventions as artifact_utils.update_frontmatter, minus the schema
    check."""
    from artifact_utils import read_frontmatter
    data, body = read_frontmatter(s_path)
    data = data if isinstance(data, dict) else {}
    data["decompose_complete"] = False
    yaml_str = yaml.dump(data, default_flow_style=False, sort_keys=False,
                         allow_unicode=True)
    tmp_path = f"{s_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(f"---\n{yaml_str}---\n{body}")
    os.replace(tmp_path, s_path)


def _summary_unbuildable(strat_id):
    """Whether the decomposition summary cannot be consumed by the report
    builders (host and agent-side copies alike): unreadable, empty/non-dict
    frontmatter, non-integer epic_count, or a non-regular file (e.g. a
    symlink, which the host publish gate refuses outright). The stub review
    was just written, so any ArtifactError from build_row is the summary's
    fault — build_row also covers symlinks that are dangling (os.path.exists
    returns False for them, so lexists is checked first)."""
    s_path = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
    if not os.path.lexists(s_path):
        return False
    try:
        if not stat.S_ISREG(os.lstat(s_path).st_mode):
            return True
    except OSError:
        return False
    try:
        from generate_run_report import build_row
        build_row(strat_id)
    except Exception:
        return True
    return False


def _subagent_cap():
    try:
        return max(1, int(os.environ.get("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS",
                                         str(DEFAULT_SUBAGENT_CAP))))
    except ValueError:
        return DEFAULT_SUBAGENT_CAP


def _stamp_phase_entry(state):
    """Freshness anchor (#85): the timestamp the pipeline entered the current
    phase. check_id counts an artifact older than this anchor as pending, so
    a revise/re-review cycle can never advance on a file written by an
    earlier cycle — the class the production lifetime audit documented
    (rfe-creator's AISDLC-33 fix, reduced to the part that still applies:
    the barrier itself is the blocking Agent call, so only the stale-cycle
    trust remains to anchor). Stamped once per phase entry; a repeated
    next-action in the same phase never rewrites it."""
    phase = state["phase"]
    if state.get("phase_entry_for") == phase:
        return state.get("phase_entry_ns")
    # Nanosecond resolution: a whole-second floor would admit a same-second
    # file written just before the stamp. There is no string fallback —
    # nothing produces one, and a cycle phase without this anchor fails
    # closed (see _freshness_anchor).
    state["phase_entry_for"] = phase
    state["phase_entry_ns"] = time.time_ns()
    state["launch_attempts"] = {}
    return state["phase_entry_ns"]


def _freshness_anchor(state, phase):
    """The phase-entry freshness floor for ``phase``, failing closed (#85).

    Cycle phases MUST have a nanosecond anchor: a missing one means the
    state predates the blocking-dispatch protocol or is corrupt, and
    silently passing ``None`` would disable the floor — the one fail-open
    hole in an otherwise fail-closed gate. The caller cannot continue.
    """
    if phase not in CYCLE_PHASES:
        return None
    ns = state.get("phase_entry_ns")
    if not isinstance(ns, int) or ns <= 0:
        print(f"next-action: cycle phase {phase} has no phase_entry_ns"
              " in tmp/pipeline-state.yaml — the state predates the"
              " blocking-dispatch protocol or is corrupt. Delete"
              " tmp/pipeline-state.yaml and restart the run.",
              file=sys.stderr)
        sys.exit(1)
    return ns


def _set_phase(state, next_phase):
    state["phase"] = next_phase
    _stamp_phase_entry(state)
    _save_state(state)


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


# ---------- Validated-state drift check ----------
#
# Known limit, accepted deliberately: an edit made after a wave's blocking
# calls return but before next-action runs is absorbed into the consumption
# baseline — from this gate's point of view it is indistinguishable from the
# agent's own output. A dispatcher that hand-authors an artifact instead of
# launching an agent does not trip this check; it trips the artifact judges
# instead (they grade content, not authorship). This gate exists to catch
# late writes, not to attribute authorship.
#
# Completion is a process exit, not a marker file, so a subagent cannot
# outlive its consumption — the one writer left that could quietly change a
# consumed artifact is the dispatcher's shell. This is the deterministic
# backstop: record what each agent phase consumed, compare at REPORT → DONE,
# and fail the run rather than publish anything that no longer matches.
# Not a security boundary; there is deliberately no restore.

STATE_MANIFEST_FILE = "tmp/pipeline-manifest.json"
_VALIDATED_DOMAINS = ("artifacts/strat-tasks", "artifacts/epic-tasks",
                      "artifacts/epic-reviews", "artifacts/repo-resolution")


def _hash_ids(ids):
    """Return {ID: {path: sha256}} for each ID's files in the validated domains."""
    hashes = {}
    for strat_id in ids:
        sid = glob.escape(strat_id)
        entry = {}
        for domain in _VALIDATED_DOMAINS:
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

    Known limit: the baseline is replaced per validated domain each time an
    agent phase is consumed, so a late write landing between two consumptions
    becomes the new baseline, and the check reliably reports drift only after
    the last consumption (before DONE). Per-phase baselines are a deliberate
    omission.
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


def _verify_validated_state():
    """Compare the validated artifact state; returns a list of problems."""
    if not os.path.exists(STATE_MANIFEST_FILE):
        if not _read_ids("tmp/pipeline-all-ids.txt"):
            return []  # zero-strategy run: no agent phase, nothing consumed
        return [f"no validated-state manifest at {STATE_MANIFEST_FILE}"]
    with open(STATE_MANIFEST_FILE) as f:
        manifest = json.load(f)
    return _manifest_mismatches(manifest)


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
    phase = state["phase"]
    config = PHASE_CONFIG.get(phase, {})
    consumed = None
    if config.get("type") == "agent" and not dry_run:
        consumed = _read_ids(config["ids_file"])
    next_phase, summary = _transition_body(state, dry_run)
    if consumed is not None:
        _record_manifest(consumed)
        state["validated_manifest"] = True
    return next_phase, summary


def _transition_body(state, dry_run=False):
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

    # --- REPORT → DONE (with optional announce) ---
    if phase == "REPORT":
        if not dry_run:
            _verify_run_report(state)
            if (state.get("validated_manifest")
                    or os.path.exists(STATE_MANIFEST_FILE)):
                problems = _verify_validated_state()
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
    for f in glob.glob("tmp/pipeline-batch-*-ids.txt"):
        os.remove(f)
    # The retry list is written during a run and must be reset here: a
    # leftover from a previous run would make error_collect.py treat it
    # as an interrupted collection and trust the stale list.
    for f in ("tmp/pipeline-retry-ids.txt", "tmp/pipeline-retry-ids.txt.tmp"):
        if os.path.exists(f):
            os.remove(f)
    # An empty ids file is a valid zero-strategy run only when discovery
    # wrote it in this run; a stale one from a previous run must not satisfy
    # REPORT before discovery has run.
    if os.path.exists("tmp/pipeline-all-ids.txt"):
        os.remove("tmp/pipeline-all-ids.txt")
    # A manifest from a previous run would keep this run's DONE drift
    # check anchored to strategies this run never validated (IDs may differ
    # and artifacts legitimately change between runs). The run re-creates
    # one when its first agent phase is consumed.
    for f in ("tmp/pipeline-manifest.json", "tmp/pipeline-manifest.json.tmp"):
        if os.path.exists(f):
            os.remove(f)
    if os.path.exists(DISPATCH_MARKER):
        os.remove(DISPATCH_MARKER)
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
    # Two jumps are valid, both only straight after init. BATCH_START starts
    # the pipeline. REPORT is the zero-strategy shortcut: it also requires
    # that discovery wrote an empty IDs file this run (init deletes stale
    # ones). Every other phase is reached through next-action, so no phase
    # — the checks before DONE included — can be skipped (#85 phase-jump
    # guard, carried from the #89 design).
    if args in (["BATCH_START"], ["REPORT"]):
        state = _load_state()
        if state.get("phase") != "INIT":
            print(f"set-phase {args[0]} is only valid straight after init,"
                  f" not from phase {state.get('phase')}.", file=sys.stderr)
            sys.exit(1)
    else:
        print("Usage: set-phase BATCH_START | set-phase REPORT\n"
              "set-phase only starts the pipeline (BATCH_START), or, for a"
              " zero-strategy run, jumps to REPORT. Every other phase is"
              " reached through next-action; phases cannot be skipped.",
              file=sys.stderr)
        sys.exit(1)
    if args == ["REPORT"]:
        ids_file = "tmp/pipeline-all-ids.txt"
        if not os.path.exists(ids_file) or _read_ids(ids_file):
            print("set-phase REPORT is only valid for a zero-strategy run:"
                  f" {ids_file} must exist and be empty.", file=sys.stderr)
            sys.exit(1)
    _set_phase(state, args[0])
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
        config["wave_size"] = max(1, min(max_concurrent, _subagent_cap())
                                   // (1 + n_parallel))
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
            _set_phase(state, next_phase)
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
                    _set_phase(state, next_phase)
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
            # Freshness floor applies only to phases that revisit work an
            # earlier cycle produced: single-visit phases (FETCH included)
            # accept preloaded inputs that predate phase entry — the eval
            # harness provisions strategy files before init (#85). A cycle
            # phase without an anchor fails closed (_freshness_anchor).
            since = _freshness_anchor(state, phase)
            for strat_id in all_ids:
                for pphase in phases_to_check:
                    if check_id(pphase, strat_id, since=since) == "pending":
                        remaining.append(strat_id)
                        break

            # Bounded relaunch (#85): a blocking agent that returns without
            # completing keeps its strategy pending forever; relaunching it
            # past MAX_LAUNCH_ATTEMPTS would burn the job's wall clock on a
            # deterministic failure. The cap is recorded the way the pipeline
            # records every other per-strategy failure: as the review file's
            # error row — the same shape the review agent itself writes for
            # "decomposition summary missing" (review-agent.md Step 1.3).
            # Every consumer already reads this — the poller's error state,
            # BATCH_DONE's error scan, error_collect's retry routing and
            # build_row's error row — so no other signature changes.
            # Stubs are written BEFORE the id file is rewritten and the
            # state saved, and a pre-existing entry at the review path is
            # removed first (any agent's output there made it cap-worthy
            # already), so an interrupted write cannot leave the id out of
            # the phase with no stub and no record. A per-id failure stops
            # the run loudly — a half-recorded cap cannot be left dangling.
            # A body-only or otherwise unreadable decomposition summary is
            # quarantined (renamed aside) in the same loop, or REPORT would
            # die on it before any row reaches the report (#85).
            attempts = state.get("launch_attempts") or {}
            fresh_caps = [i for i in remaining
                          if attempts.get(i, 0) >= MAX_LAUNCH_ATTEMPTS]
            # A crash between a cap stub and the id-list rewrite can leave a
            # cap-stubbed strategy on the phase list; a resumed run would
            # then route it into revise. Finish the interrupted cleanup by
            # treating cap stubs as already-recorded caps (#85).
            already_capped = []
            if all_ids:
                from artifact_utils import read_frontmatter as _read_fm
                for strat_id in all_ids:
                    if strat_id in fresh_caps:
                        continue
                    r_path = (f"artifacts/epic-reviews/"
                              f"{strat_id}-decomp-review.md")
                    if not os.path.isfile(r_path):
                        continue
                    try:
                        rdata, _ = _read_fm(r_path)
                    except Exception:
                        continue
                    err = (rdata or {}).get("error")
                    if isinstance(err, str) and err.startswith("launch cap:"):
                        already_capped.append(strat_id)
            if fresh_caps or already_capped:
                capped_set = set(fresh_caps)
                remove_set = capped_set | set(already_capped)
                if already_capped:
                    print(f"next-action: finishing interrupted cap cleanup"
                          f" for {', '.join(sorted(already_capped))}:"
                          " stub already recorded, removing from phase",
                          file=sys.stderr)
                for strat_id in fresh_caps:
                    _record_cap_stub(strat_id, phase)
                # Interrupted-cap recovery: the IDs we are about to drop may
                # still hold an unbuildable summary from the crashed attempt.
                # The quarantine and the revise-invalidation are idempotent,
                # so running them for the already-capped set too is safe.
                for strat_id in fresh_caps + already_capped:
                    _quarantine_and_invalidate_summary(strat_id, phase)
                # The capped strategies are terminal: their stub reviews and
                # quarantined/invalidated summaries are the settled state.
                # Re-record their manifest baseline now, or the drift check
                # at DONE flags these cap-time writes as late writers and
                # strands every healthy strategy in the batch.
                _record_manifest(remove_set)
                _write_ids(ids_file,
                           [i for i in all_ids
                            if i not in remove_set])
                if fresh_caps:
                    print(f"next-action: {', '.join(sorted(fresh_caps))} failed"
                          f" {MAX_LAUNCH_ATTEMPTS} launches in phase {phase}"
                          " and remains pending: recorded as error rows and"
                          " removed from the phase; the error-collection retry"
                          " may pick them up once more. The run continues"
                          " around them.",
                          file=sys.stderr)
                remaining = [i for i in remaining
                             if i not in remove_set]

            if not remaining:
                if config.get("post_verify"):
                    _run_script(config["post_verify"])
                next_phase, summary = advance(state)
                _set_phase(state, next_phase)
                print(summary, file=sys.stderr)
                continue

            max_concurrent = int(state.get("batch_size", 25))
            n_parallel = len(config.get("parallel", []))
            wave_size = max(1, min(max_concurrent, _subagent_cap())
                                 // (1 + n_parallel))

            wave_ids = remaining[:wave_size]
            wave_num = 1 + (len(all_ids) - len(remaining)) // wave_size
            total_waves = max(1, -(-len(all_ids) // wave_size))

            if config.get("pre_script"):
                for strat_id in wave_ids:
                    cmd = config["pre_script"].replace("{ID}", strat_id)
                    _run_script(cmd)

            attempts = state.get("launch_attempts") or {}
            for strat_id in wave_ids:
                attempts[strat_id] = attempts.get(strat_id, 0) + 1
            state["launch_attempts"] = attempts

            _save_state(state)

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


def _check_agent_phase_complete(config, since=None):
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
            if check_id(phase, strat_id, since=since) == "pending":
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
        since = _freshness_anchor(state, phase)
        if not _check_agent_phase_complete(config, since=since):
            print(f"advance: agent phase {phase} has pending agents."
                  f" Run: python3 scripts/pipeline_state.py"
                  f" next-action",
                  file=sys.stderr)
            sys.exit(1)
    next_phase, summary = advance(state, dry_run=dry_run)
    if not dry_run:
        _set_phase(state, next_phase)
    print(summary)


def cmd_set(args):
    if not args:
        print("Usage: set total_batches=<M>", file=sys.stderr)
        sys.exit(1)
    state = _load_state()
    for arg in args:
        if "=" not in arg:
            print(f"Invalid key=value: {arg}", file=sys.stderr)
            sys.exit(1)
        if arg.split("=", 1)[0] not in SETTABLE_KEYS:
            # An allowlist, not a denylist (#85): every other key — the
            # phase, the freshness anchor, the relaunch counters, and
            # anything the state machine adds later — is owned by the
            # state machine. `set` exists for the dispatcher-computed
            # setup values in SETTABLE_KEYS only.
            print("set: only " + ", ".join(sorted(SETTABLE_KEYS)) +
                  " may be set; every other key is state-machine-owned."
                  " Use set-phase BATCH_START to start the pipeline;"
                  " every other phase is reached through next-action.",
                  file=sys.stderr)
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
     a. In ONE message, launch a blocking Agent call per entry in agents
        (prompt = vars + "\\n\\nRead " + prompt_file + " and follow all
        instructions exactly.", subagent_type if present). Never set
        run_in_background, and never split a wave across messages.
     b. Your turn resumes only when every launched agent's process has
        exited and returned. Then go to 1: next-action verifies the
        artifacts and advances. An agent that fails or stops early leaves
        no valid artifacts behind: the artifacts stay authoritative,
        next-action relaunches what is pending and caps any strategy at a
        small launch cap per phase — the dispatcher never writes or
        overwrites a subagent's artifacts; corrective work goes through the
        recovery paths (relaunch, revise, error rows)."""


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
    "next-action": cmd_next_action,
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
