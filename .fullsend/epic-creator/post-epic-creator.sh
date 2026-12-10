#!/usr/bin/env bash
# post-epic-creator.sh — Report agent-result.json after the sandbox exits.
set -euo pipefail

: "${TARGET_REPO_DIR:?TARGET_REPO_DIR is required}"
: "${FULLSEND_VALIDATED_ITERATION_DIR:?FULLSEND_VALIDATED_ITERATION_DIR is required}"
: "${REPO_DIR:?REPO_DIR is required}"

RESULT_FILE="${FULLSEND_VALIDATED_ITERATION_DIR}/agent-result.json"

if [[ ! -f "${RESULT_FILE}" ]]; then
  echo "ERROR: agent-result.json not found at ${RESULT_FILE}, $(pwd)"
  exit 1
fi

ACTION=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["action"])' "${RESULT_FILE}")
PIPELINE=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("pipeline", ""))' "${RESULT_FILE}")
SUMMARY=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("summary", ""))' "${RESULT_FILE}")

echo "Result: action=${ACTION} pipeline=${PIPELINE}"
echo "Summary: ${SUMMARY}"

# Publication boundary for the run report. The sandbox has exited, so no
# background agent can still write artifacts. Regenerate the report from the
# extracted artifacts and verify it, so a late write after the pipeline
# reached DONE cannot leave a report that contradicts them. This runs against
# the extracted REPO_DIR BEFORE anything is copied into the target: if the
# publisher fails (or cannot even start) the hook exits nonzero here and the
# target keeps its previous tmp/ and artifacts/ untouched, so a stale report
# is never left behind. The publisher only reads the agent-writable checkout
# as data; it is never run from it.
#
# The extracted tmp/ and artifacts/ roots are agent-controlled. A root that is
# a symlink would pass the -d checks below and let the host-side chmod -R
# reach whatever it points at, so reject it first, whatever the action is.
for name in tmp artifacts; do
  if [[ -L "${REPO_DIR}/${name}" ]]; then
    echo "ERROR: ${REPO_DIR}/${name} is a symlink; refusing to publish" >&2
    exit 1
  fi
done

if [[ "${ACTION}" == "completed" ]]; then
  PUBLISHER="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/publish-run-report.py"
  if [[ ! -f "${PUBLISHER}" ]]; then
    echo "ERROR: run report publisher not found at ${PUBLISHER}" >&2
    exit 1
  fi
  python3 -I "${PUBLISHER}" "${REPO_DIR}"
fi

# Stage the complete tree next to the target (same filesystem), then swap each
# directory in with a rename. A copy that fails midway aborts here with the
# live tmp/ and artifacts/ untouched, so a report is never visible beside a
# missing or partial summary or review. If a rename fails, or the hook is
# interrupted (TERM/INT/HUP), the swaps already made are rolled back.
STAGE="$(mktemp -d "${TARGET_REPO_DIR%/}/.epic-creator-stage.XXXXXX")"
# The staging directory also holds the only surviving copy of the previous
# tmp/ and artifacts/ once they are moved aside. KEEP_STAGE is 1 for the whole
# swap phase and is cleared only after every swap succeeded or a rollback
# finished cleanly, so any other exit (a signal that bypasses rollback, a
# failed rollback) keeps the stage for manual recovery.
KEEP_STAGE=0
cleanup_stage() {
  if [[ "${KEEP_STAGE}" == "1" ]]; then
    echo "ERROR: rollback failed or never completed; previous tmp/artifacts may be in ${STAGE}/old. Staging directory kept for manual recovery." >&2
    return 0
  fi
  # A sealed previous artifacts/ (see below) has no write bits and would
  # block rm -rf, so restore owner write on the staging tree first.
  # (No `--` before the path: BSD chmod does not support it, and a failing
  # cleanup chmod would flip a successful publish to a failure.)
  chmod -R u+w "${STAGE}" 2>/dev/null || true
  rm -rf -- "${STAGE}"
}
trap cleanup_stage EXIT
mkdir "${STAGE}/new" "${STAGE}/old"

NAMES=()
for name in tmp artifacts; do
  if [[ -d "${REPO_DIR}/${name}" ]]; then
    cp -R -p "${REPO_DIR}/${name}" "${STAGE}/new/${name}"
    # A run that reached DONE sealed its artifact domains read-only (no write
    # bits on files or directories), and cp -R keeps the mode bits with or
    # without -p. Restore owner write on the copy that will be installed.
    chmod -R u+w "${STAGE}/new/${name}"
    NAMES+=("${name}")
  fi
done

SWAPPED=()
# Restore each tree from the filesystem state, so it is correct wherever the
# swap was interrupted: a backup in old/ goes back; with no backup, an
# installed new tree (gone from new/) is removed; a target still untouched is
# left alone. Signals are ignored meanwhile so recovery is not itself cut
# short. KEEP_STAGE is cleared only if every step succeeded.
rollback() {
  trap '' TERM INT HUP
  local n ok=1
  for n in ${SWAPPED[@]+"${SWAPPED[@]}"}; do
    if [[ -e "${STAGE}/old/${n}" || -L "${STAGE}/old/${n}" ]]; then
      # If the installed tree cannot be removed, mv would move the backup
      # inside it (n/n), mixing both trees and taking the backup out of
      # STAGE/old. Leave the backup there for manual recovery instead.
      if rm -rf -- "${TARGET_REPO_DIR}/${n}"; then
        mv -- "${STAGE}/old/${n}" "${TARGET_REPO_DIR}/${n}" || ok=0
      else
        ok=0
      fi
    elif [[ ! -e "${STAGE}/new/${n}" && ! -L "${STAGE}/new/${n}" ]]; then
      rm -rf -- "${TARGET_REPO_DIR}/${n}" || ok=0
    fi
  done
  if [[ "${ok}" == "1" ]]; then
    KEEP_STAGE=0
  fi
}
on_signal() {
  rollback
  exit "$1"
}
KEEP_STAGE=1
trap 'on_signal 143' TERM
trap 'on_signal 130' INT
trap 'on_signal 129' HUP
for name in ${NAMES[@]+"${NAMES[@]}"}; do
  SWAPPED+=("${name}")
  if [[ -e "${TARGET_REPO_DIR}/${name}" || -L "${TARGET_REPO_DIR}/${name}" ]]; then
    # A sealed previous copy cannot be renamed to another parent directory
    # (that needs write on the directory itself); restore owner write first.
    # A symlinked target is only renamed, never chmod'ed: chmod -R would
    # follow it and change the mode of whatever it points at.
    if [[ ! -L "${TARGET_REPO_DIR}/${name}" ]]; then
      chmod -R u+w "${TARGET_REPO_DIR}/${name}" || { rollback; exit 1; }
    fi
    mv -- "${TARGET_REPO_DIR}/${name}" "${STAGE}/old/${name}" || { rollback; exit 1; }
  fi
  mv -- "${STAGE}/new/${name}" "${TARGET_REPO_DIR}/${name}" || { rollback; exit 1; }
done
trap - TERM INT HUP
KEEP_STAGE=0

case "${ACTION}" in
  completed|skipped) exit 0 ;;
  failed) echo "agent reported failure" >&2; exit 1 ;;
  *) echo "unknown action: ${ACTION}" >&2; exit 1 ;;
esac
