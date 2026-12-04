#!/usr/bin/env python3
"""Pipeline state machine for the thin dispatcher.

Phase tracking, config, and transition logic for epic-decompose.

Usage:
    python3 scripts/pipeline_state.py init [--batch-size N] [--headless]
    python3 scripts/pipeline_state.py get-phase
    python3 scripts/pipeline_state.py set-phase <PHASE>
    python3 scripts/pipeline_state.py get-phase-config
    python3 scripts/pipeline_state.py run-phase
    python3 scripts/pipeline_state.py advance [--dry-run]
    python3 scripts/pipeline_state.py set-wave <IDs>
    python3 scripts/pipeline_state.py set key=value ...
    python3 scripts/pipeline_state.py get <key>
    python3 scripts/pipeline_state.py status
    python3 scripts/pipeline_state.py diagnose
    python3 scripts/pipeline_state.py quiesced
    python3 scripts/pipeline_state.py verify-final
"""

import argparse
import filecmp
import glob
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import yaml

# Resolver paths come from the module that owns them, so a change to the
# manifest or artifact location is one edit, not three.
from repository_paths import MANIFEST_PATH, marker_path, request_path, result_path

STATE_FILE = "tmp/pipeline-state.yaml"
WAVE_IDS_FILE = "tmp/pipeline-wave-ids.txt"
DISPATCH_MARKER = "tmp/.dispatch-marker"

# Per-ID copies of each agent phase's artifacts, taken when the pipeline
# consumes the wave (see _freeze_consumed). VERIFY restores them, so a
# subagent that keeps writing after its completion marker cannot change
# what gets published.
VALIDATED_DIR = "tmp/validated"
# Freezes refused because of a symlink, one line each. VERIFY fails on any
# entry: a domain that was never frozen cannot be restored or trusted.
FREEZE_REFUSED_FILE = "tmp/validated-refused.txt"
# Successful freezes, one "frozen <id> <domain>" line each. VERIFY requires
# every listed snapshot to still be a real directory: a deleted or replaced
# snapshot must not look like a domain that was never frozen.
FREEZE_DONE_FILE = "tmp/validated-frozen.txt"

# Artifact directory (under artifacts/) each poll phase's agent owns.
FREEZE_DOMAINS = {
    "fetch": "strat-tasks",
    "decompose": "epic-tasks",
    "review_decomp": "epic-reviews",
    "revise_decomp": "epic-tasks",
}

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
    "QUIESCE", "VERIFY",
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

    # --- Completion: the dispatcher owns it (quiesce, verify, then exit) ---
    "QUIESCE": {"type": "quiesce"},
    "VERIFY": {
        "type": "script",
        "command": "python3 scripts/pipeline_state.py verify-final",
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


# ---------- Validated-state freeze ----------


def _safe_id(strat_id):
    """Whether an ID can be used as a single path component."""
    return (bool(strat_id) and strat_id not in (".", "..")
            and os.path.basename(strat_id) == strat_id)


def _domain_files(domain, strat_id):
    """On-disk artifact files (and symlinks) for one ID in one domain."""
    if domain == "strat-tasks":
        pattern = f"{glob.escape(strat_id)}.md"
    else:
        pattern = f"{glob.escape(strat_id)}-*"
    paths = glob.glob(os.path.join("artifacts", domain, pattern))
    return sorted(p for p in paths if os.path.islink(p) or os.path.isfile(p))


def _symlinked_component(path):
    """First component of a relative path that is a symlink, else None.

    Includes the final component. Used to refuse restoring through a
    directory a late writer replaced with a symlink.
    """
    parts = os.path.normpath(path).split(os.sep)
    for i in range(1, len(parts) + 1):
        prefix = os.path.join(*parts[:i])
        if os.path.islink(prefix):
            return prefix
    return None


def _record_refused_freeze(line):
    """Persist a refused freeze for verify-final (never written through a link)."""
    if os.path.islink(FREEZE_REFUSED_FILE):
        os.remove(FREEZE_REFUSED_FILE)
    with open(FREEZE_REFUSED_FILE, "a") as f:
        f.write(line + "\n")


def _record_frozen(strat_id, domain):
    """Persist a successful freeze for verify-final (never written through a link)."""
    line = f"frozen {strat_id} {domain}"
    if os.path.islink(FREEZE_DONE_FILE):
        os.remove(FREEZE_DONE_FILE)
    if line in _read_ids(FREEZE_DONE_FILE):
        return
    with open(FREEZE_DONE_FILE, "a") as f:
        f.write(line + "\n")


def _frozen_domains(ids):
    """Set of (id, domain) freezes recorded as successful, plus error lines."""
    if os.path.islink(FREEZE_DONE_FILE):
        return set(), [f"{FREEZE_DONE_FILE} is a symlink"]
    wanted = set(ids)
    done = set()
    for line in _read_ids(FREEZE_DONE_FILE):
        parts = line.split(" ")
        if len(parts) == 3 and parts[0] == "frozen" and parts[1] in wanted:
            done.add((parts[1], parts[2]))
    return done, []


def _refused_freezes(ids):
    """Recorded refusals for the given IDs, as error lines."""
    if os.path.islink(FREEZE_REFUSED_FILE):
        return [f"{FREEZE_REFUSED_FILE} is a symlink"]
    if not os.path.exists(FREEZE_REFUSED_FILE):
        return []
    with open(FREEZE_REFUSED_FILE) as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    return [ln for ln in lines
            if any(ln.startswith(f"refused to freeze {i} ") for i in ids)]


def _recorded_freeze_ids():
    """IDs named by any recorded freeze or refusal, unfiltered by scope.

    Returns (ids, errors). verify-final reconciles its scope against this,
    so an ID that was frozen (or refused) cannot drop out of the manifest.
    """
    ids = set()
    errors = []
    for path, id_index, prefix in (
            (FREEZE_DONE_FILE, 1, ["frozen"]),
            (FREEZE_REFUSED_FILE, 3, ["refused", "to", "freeze"])):
        if os.path.islink(path):
            errors.append(f"{path} is a symlink")
            continue
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for line in f:
                parts = line.strip().split(" ")
                if parts[:len(prefix)] == prefix and len(parts) > id_index:
                    ids.add(parts[id_index])
    return ids, errors


def _invalidate_snapshots(strat_id):
    """Empty a strategy's decomposition and review snapshots.

    Used when repository verification deletes the strategy's epic and
    review artifacts: a snapshot from an earlier attempt must not let
    verify-final restore them. The snapshot is replaced by an empty one
    and the frozen record kept, so VERIFY removes anything that
    reappears for the ID instead of leaving the domain unchecked.
    """
    if not _safe_id(strat_id):
        return
    for domain in ("epic-tasks", "epic-reviews"):
        dest = os.path.join(VALIDATED_DIR, strat_id, domain)
        bad = _symlinked_component(dest)
        if bad:
            print(f"WARNING: not invalidating {strat_id} {domain}: {bad} is"
                  " a symlink", file=sys.stderr)
            _record_refused_freeze(
                f"refused to freeze {strat_id} {domain}: {bad} is a symlink")
            continue
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        elif os.path.lexists(dest):
            os.remove(dest)
        os.makedirs(dest)
        _record_frozen(strat_id, domain)


def _freeze_consumed(phase):
    """Snapshot the artifacts of an agent phase the pipeline just consumed.

    Runs after the phase's pipeline-side work (score computation), so the
    snapshot is the state the next phase reviews and the run publishes.
    A snapshot destination or artifact source directory that is (or sits
    under) a symlink is skipped with a warning, never deleted or written
    through. The refusal is recorded in FREEZE_REFUSED_FILE so that
    verify-final blocks publication of the never-frozen domain.
    """
    config = PHASE_CONFIG.get(phase, {})
    domain = FREEZE_DOMAINS.get(config.get("poll_phase"))
    if config.get("type") != "agent" or not domain:
        return
    for strat_id in _read_ids(config.get("ids_file", "")):
        if not _safe_id(strat_id):
            continue
        dest = os.path.join(VALIDATED_DIR, strat_id, domain)
        bad = (_symlinked_component(dest)
               or _symlinked_component(os.path.join("artifacts", domain)))
        if bad:
            print(f"WARNING: not freezing {strat_id} {domain}: {bad} is a"
                  " symlink", file=sys.stderr)
            _record_refused_freeze(
                f"refused to freeze {strat_id} {domain}: {bad} is a symlink")
            continue
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        os.makedirs(dest)
        for path in _domain_files(domain, strat_id):
            if os.path.islink(path):
                print(f"WARNING: not freezing {path}: it is a symlink",
                      file=sys.stderr)
                _record_refused_freeze(
                    f"refused to freeze {strat_id} {domain}:"
                    f" {path} is a symlink")
            elif os.path.isfile(path):
                shutil.copy2(path, os.path.join(dest, os.path.basename(path)))
        _record_frozen(strat_id, domain)


def _restore_validated(ids):
    """Make on-disk artifacts match the frozen state for each ID.

    Removes files created after the freeze and restores frozen files that
    were changed or deleted. Domains never frozen for an ID are left alone;
    a domain recorded as frozen whose snapshot is missing or not a directory
    is an error. A domain whose artifact or snapshot directory (or any
    ancestor) is a symlink, or whose snapshot holds a non-regular file, is
    refused and reported as an error rather than read or written through.
    Returns (changes, errors): lists of human-readable lines.
    """
    changes = []
    done, errors = _frozen_domains(ids)
    for strat_id in ids:
        if not _safe_id(strat_id):
            continue
        for domain in sorted(set(FREEZE_DOMAINS.values())):
            frozen_dir = os.path.join(VALIDATED_DIR, strat_id, domain)
            artifact_dir = os.path.join("artifacts", domain)
            bad = _symlinked_component(frozen_dir)
            if not bad:
                if not os.path.isdir(frozen_dir):
                    if (strat_id, domain) in done:
                        errors.append(
                            f"refusing to restore {strat_id} {domain}:"
                            f" snapshot {frozen_dir} is missing or not a"
                            " directory")
                    continue
                bad = _symlinked_component(artifact_dir)
            if bad:
                errors.append(f"refusing to restore {strat_id} {domain}:"
                              f" {bad} is a symlink")
                continue
            frozen = {name: os.path.join(frozen_dir, name)
                      for name in os.listdir(frozen_dir)}
            not_regular = sorted(
                n for n, src in frozen.items()
                if os.path.islink(src) or not os.path.isfile(src))
            if not_regular:
                errors.append(f"refusing to restore {strat_id} {domain}:"
                              f" frozen source(s) {', '.join(not_regular)}"
                              " not regular files")
                continue
            current = {os.path.basename(p): p
                       for p in _domain_files(domain, strat_id)}
            for name, path in current.items():
                if name not in frozen:
                    os.remove(path)
                    changes.append(f"removed late write {path}")
            for name, src in sorted(frozen.items()):
                dst = os.path.join("artifacts", domain, name)
                if (name in current and not os.path.islink(dst)
                        and filecmp.cmp(src, dst, shallow=False)):
                    continue
                if os.path.lexists(dst):
                    os.remove(dst)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                changes.append(f"restored validated {dst}")
    return changes, errors


def _seal_targets():
    """Real (non-symlinked) validated-domain directories and their files.

    Returns (dirs, files). A symlinked domain directory, or one under a
    symlinked ancestor, and any symlinked file are skipped: chmod would
    follow the link and change a path outside the artifacts.
    """
    dirs, files = [], []
    for domain in sorted(set(FREEZE_DOMAINS.values())):
        path = os.path.join("artifacts", domain)
        if _symlinked_component(path) or not os.path.isdir(path):
            continue
        dirs.append(path)
        with os.scandir(path) as entries:
            for entry in entries:
                if (not entry.is_symlink()
                        and entry.is_file(follow_symlinks=False)):
                    files.append(entry.path)
    return dirs, files


def _seal_artifacts():
    """Make the validated artifact domains read-only (seal-on-exit).

    Last act of verify-final: a writer that survived QUIESCE and tries to
    write after the check fails on a permission error instead of silently
    changing published state. A backstop against accidental late writes
    only; it does not defend against a deliberate or privileged writer
    (root ignores mode bits).

    Sealed directories also block deleting their contents, including
    teardown. That is acceptable for container sandboxes, which are
    discarded wholesale. init and every BATCH_START call _unseal_artifacts.
    scripts/submit.py unseals the epic files it writes before any Jira write.

    A path that cannot be sealed does not stop the others. Returns the list
    of "<path>: <reason>" lines for the paths that could not be sealed.
    """
    dirs, files = _seal_targets()
    errors = []
    for path in files + dirs:
        try:
            os.chmod(path, os.stat(path).st_mode & ~0o222)
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return errors


def _unseal_artifacts():
    """Undo _seal_artifacts. Idempotent; a no-op on unsealed directories.

    Called from init and at every BATCH_START, because resume paths can
    skip init. Directories are unsealed before their files are touched.
    """
    dirs, _ = _seal_targets()
    for path in dirs:
        os.chmod(path, os.stat(path).st_mode | 0o700)
    # Re-scan: a sealed directory could not be listed before it was unsealed.
    _, files = _seal_targets()
    for path in files:
        os.chmod(path, os.stat(path).st_mode | 0o200)


def _unscored_epics(ids):
    """Epics with a signal block but a null score/class, or no frontmatter.

    Equivalent of the null-score check in check_ai_scores.py (#74).
    Returns a list of "<path>: <reason>" lines.
    """
    from artifact_utils import read_frontmatter
    problems = []
    for strat_id in ids:
        if not _safe_id(strat_id):
            continue
        prefix = os.path.join("artifacts", "epic-tasks", glob.escape(strat_id))
        paths = sorted(glob.glob(f"{prefix}-E[0-9][0-9][0-9].md")
                       + glob.glob(f"{prefix}-BRANCH-*-E[0-9][0-9][0-9].md"))
        for path in paths:
            try:
                data, _ = read_frontmatter(path)
            except Exception as exc:
                problems.append(f"{path}: UNREADABLE ({exc})")
                continue
            if not data:
                problems.append(f"{path}: UNREADABLE (no frontmatter)")
                continue
            has_signals = any(isinstance(data.get(k), dict) and data.get(k)
                              for k in ("ai_signals", "investigation_signals"))
            if has_signals and (data.get("ai_implementability_score") is None
                                or data.get("ai_implementability") is None):
                problems.append(f"{path}: NULL ai_implementability score")
    return problems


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
            # An earlier attempt may have frozen these artifacts; VERIFY
            # would restore them from that snapshot.
            _invalidate_snapshots(strat_id)
    return f"verified={len(ids) - len(invalid)} invalid={len(invalid)}"


def advance(state, dry_run=False):
    """Compute and apply the next phase transition.

    Leaving an agent phase freezes that phase's artifacts (see
    _freeze_consumed) after its pipeline-side work has run.

    Returns (next_phase, summary_line).
    """
    phase = state["phase"]
    result = _transition(state, dry_run)
    if not dry_run:
        _freeze_consumed(phase)
    return result


def _transition(state, dry_run=False):
    phase = state["phase"]

    # --- BATCH_START: reset counters, populate active IDs ---
    if phase == "BATCH_START":
        batch = state.get("batch", 0) + 1
        if not dry_run:
            _unseal_artifacts()
            state["batch"] = batch
            batch_file = f"tmp/pipeline-batch-{batch}-ids.txt"
            _copy_ids(batch_file, "tmp/pipeline-active-ids.txt")
        return "FETCH", f"BATCH_START → FETCH: batch={batch}"

    # --- Linear main sequence ---
    sequence = _main_sequence(state)
    if phase in sequence[:-1]:
        nxt = sequence[sequence.index(phase) + 1]
        if phase == "DECOMPOSE" and not dry_run:
            _compute_ai_scores("tmp/pipeline-active-ids.txt")
        if phase == "RESOLVE_REPOSITORIES":
            return nxt, f"{phase} → {nxt}: {_verify_resolutions(dry_run)}"
        return nxt, f"{phase} → {nxt}"

    # --- REVIEW_DECOMP → REVISE_DECOMP (skip IDs with a clean pass) ---
    if phase == "REVIEW_DECOMP":
        from artifact_utils import read_frontmatter
        # Revise every ID unless its review passed with no issues at all.
        # A pass with minor issues is still revised (all feedback applied);
        # a missing, unreadable or self-contradictory review (pass: true with
        # a failing score or a revise recommendation) is revised to be safe.
        revise_ids = []
        for strat_id in _read_ids("tmp/pipeline-active-ids.txt"):
            review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            clean_pass = False
            if os.path.exists(review_path):
                try:
                    data, _ = read_frontmatter(review_path)
                    score = data.get("score") if data else None
                    clean_pass = bool(data and data.get("pass") is True
                                      and data.get("recommendation") == "accept"
                                      and isinstance(score, int) and score >= 10
                                      and not data.get("issues")
                                      and not data.get("error"))
                except Exception:
                    pass
            if not clean_pass:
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
        return "RE_REVIEW_CHECK", "REVISE_DECOMP → RE_REVIEW_CHECK"

    # --- RE_REVIEW_CHECK: did revision change anything? ---
    if phase == "RE_REVIEW_CHECK":
        from artifact_utils import read_frontmatter
        check_ids = _read_ids("tmp/pipeline-revise-ids.txt")
        revised_ids = []
        for strat_id in check_ids:
            decomp_path = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
            if os.path.exists(decomp_path):
                try:
                    data, _ = read_frontmatter(decomp_path)
                    if data and data.get("revised"):
                        revised_ids.append(strat_id)
                except Exception:
                    pass
        if not revised_ids:
            return "BATCH_DONE", "RE_REVIEW_CHECK → BATCH_DONE: revision made no changes"
        if not dry_run:
            _write_ids("tmp/pipeline-revise-ids.txt", revised_ids)
            # Delete old review files so the poller can detect fresh reviews
            for strat_id in revised_ids:
                review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
                if os.path.exists(review_path):
                    os.remove(review_path)
        return ("RE_REVIEW",
                f"RE_REVIEW_CHECK → RE_REVIEW: {len(revised_ids)} revised")

    # --- RE_REVIEW → REVISE_CHECK ---
    if phase == "RE_REVIEW":
        return "REVISE_CHECK", "RE_REVIEW → REVISE_CHECK"

    # --- REVISE_CHECK: only revise again if review fails, with cycle cap ---
    if phase == "REVISE_CHECK":
        from artifact_utils import read_frontmatter
        revise_ids = _read_ids("tmp/pipeline-revise-ids.txt")
        failing_ids = []
        for strat_id in revise_ids:
            review_path = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"
            if os.path.exists(review_path):
                try:
                    data, _ = read_frontmatter(review_path)
                    if data and not data.get("pass", True):
                        failing_ids.append(strat_id)
                except Exception:
                    pass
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
        return "QUIESCE", f"{summary}\nBATCH_DONE → QUIESCE"

    # --- QUIESCE → VERIFY (dispatcher stopped every background agent) ---
    if phase == "QUIESCE":
        return "VERIFY", "QUIESCE → VERIFY"

    # --- VERIFY → REPORT (final on-disk state restored and checked) ---
    if phase == "VERIFY":
        return "REPORT", "VERIFY → REPORT"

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
    if os.path.exists(DISPATCH_MARKER):
        os.remove(DISPATCH_MARKER)
    # Clear stale resolve-completion markers: preparation only runs for
    # strategies whose marker is absent, so a leftover marker would make
    # a changed strategy reuse the previous run's request and result.
    for f in glob.glob(marker_path("*")):
        os.remove(f)
    _unseal_artifacts()
    if os.path.isdir(VALIDATED_DIR):
        shutil.rmtree(VALIDATED_DIR)
    for marker in (FREEZE_REFUSED_FILE, FREEZE_DONE_FILE):
        if os.path.lexists(marker):
            os.remove(marker)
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
    # Only the pipeline entry point may be set by hand. Any other phase
    # change goes through advance, so a phase cannot be skipped (case-002
    # jumped to DONE with set-phase to get past a phase).
    if not args or args[0] != "BATCH_START":
        print("Usage: set-phase BATCH_START\n"
              "set-phase only starts the pipeline. Every other phase change"
              " goes through next-action / advance; never skip a phase.",
              file=sys.stderr)
        sys.exit(1)
    state = _load_state()
    _unseal_artifacts()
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

        # --- Script / quiesce: check dispatch marker ---
        if phase_type in ("script", "quiesce"):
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
            if phase_type == "quiesce":
                print(yaml.dump(
                    {"action": "quiesce", "phase": phase,
                     "message": QUIESCE_MESSAGE},
                    default_flow_style=False, sort_keys=False), end="")
                return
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
    if phase_type in ("script", "quiesce") and not dry_run:
        if not os.path.exists(DISPATCH_MARKER):
            print(f"advance: {phase_type} phase {phase} was not dispatched."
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


def cmd_quiesced(args):
    """Dispatcher acknowledgement: no background subagent is still running."""
    state = _load_state()
    phase = state["phase"]
    if PHASE_CONFIG.get(phase, {}).get("type") != "quiesce":
        print(f"quiesced: phase {phase} is not a quiesce phase."
              " Run: python3 scripts/pipeline_state.py next-action",
              file=sys.stderr)
        sys.exit(1)
    os.makedirs(os.path.dirname(DISPATCH_MARKER), exist_ok=True)
    with open(DISPATCH_MARKER, "w") as f:
        f.write(phase)
    print(f"[quiesced] {phase}: background agents stopped")


def cmd_verify_final(args):
    """Restore the validated artifacts over late writes, then check scores.

    Runs after QUIESCE and before REPORT/DONE. Exits 1 (blocking DONE) when
    any epic in the final on-disk state has a null AI implementability score
    or unreadable frontmatter, or when a restore was refused because an
    artifact or snapshot path is a symlink (or a frozen source is not a
    regular file), or when a freeze was refused for the same reason. Also
    exits 1 when the strategy scope (tmp/pipeline-all-ids.txt) is missing,
    empty, holds an unsafe ID, or omits an ID with a recorded freeze.

    A second restore runs after the check; if it changes anything, a writer
    was still active and verification fails, and a refusal it reports also
    fails verification. Last, the validated artifact directories are sealed
    read-only (see _seal_artifacts), pass or fail; a path that cannot be
    sealed also fails verification.
    """
    manifest = "tmp/pipeline-all-ids.txt"
    ids = list(dict.fromkeys(_read_ids(manifest)))
    scope_problems = []
    if os.path.islink(manifest):
        scope_problems.append(f"{manifest} is a symlink")
    if not ids:
        scope_problems.append(
            f"{manifest} is missing or empty: no strategy scope to verify")
    scope_problems += [f"unsafe strategy ID in {manifest}: {i!r}"
                       for i in ids if not _safe_id(i)]
    recorded, record_errors = _recorded_freeze_ids()
    scope_problems += record_errors
    scope_problems += [f"{i} has a recorded freeze but is not in {manifest}"
                       for i in sorted(recorded - set(ids))]
    # A previous verify-final may have sealed the directories.
    _unseal_artifacts()
    changes, errors = _restore_validated(ids)
    for line in changes:
        print(f"[verify] {line}", file=sys.stderr)
    problems = (scope_problems + errors + _refused_freezes(ids)
                + _unscored_epics(ids))
    # Second pass: after the check, the state must still equal the snapshot.
    # A change here means a writer was active during the restore itself.
    late_changes, late_errors = _restore_validated(ids)
    # A refusal on the second pass (e.g. a directory turned into a symlink
    # after the first) means the final state was not confirmed against the
    # snapshot. Errors repeated from the first pass are already reported.
    problems += [e for e in late_errors if e not in problems]
    if late_changes:
        for line in late_changes:
            print(f"[verify] {line}", file=sys.stderr)
        problems.append("writer still active, quiesce failed: the restore"
                        f" was undone {len(late_changes)} more time(s)"
                        " during verification")
    try:
        seal_errors = _seal_artifacts()
    except OSError as exc:
        seal_errors = [str(exc)]
    # An unsealed artifact weakens the late-write backstop: do not publish.
    problems += [f"could not seal artifacts: {e}" for e in seal_errors]
    if problems:
        print(f"[verify] FAIL: {len(problems)} problem(s), not publishable:",
              file=sys.stderr)
        for line in problems:
            print(f"  {line}", file=sys.stderr)
        sys.exit(1)
    print(f"[verify] {len(ids)} strategies verified,"
          f" {len(changes)} late write(s) reverted")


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
        if k == "phase":
            print("set: the phase key cannot be set. Use next-action /"
                  " advance; never skip a phase.", file=sys.stderr)
            sys.exit(1)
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
     If run-phase fails (VERIFY included): TaskStop every background agent,
     report the failure, and stop. Never use set-phase, set or advance to get past it.
  4. If action == launch_wave:
     a. For each agent in agents: launch background Agent(prompt=vars + "\\n\\nRead " + prompt_file + " and follow all instructions exactly.", subagent_type if present)
     b. python3 scripts/pipeline_state.py wait-for-wave (re-run on exit 3)
     c. TaskStop every agent of that wave that is still running, then go to 1
  5. If action == quiesce: TaskStop every background agent still running, then
     python3 scripts/pipeline_state.py quiesced, then go to 1"""

QUIESCE_MESSAGE = (
    "QUIESCE: stop every background agent still running (TaskStop each"
    " launched agent; one that already finished is fine), then run:"
    " python3 scripts/pipeline_state.py quiesced")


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
    "quiesced": cmd_quiesced,
    "verify-final": cmd_verify_final,
    "dispatch-context": cmd_dispatch_context,
    "post-compact-hook": cmd_post_compact_hook,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(f"Commands: {', '.join(COMMANDS)}", file=sys.stderr)
        sys.exit(1)
    COMMANDS[sys.argv[1]](sys.argv[2:])
