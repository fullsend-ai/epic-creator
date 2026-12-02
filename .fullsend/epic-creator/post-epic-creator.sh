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
# missing or partial summary or review. If a rename fails, the swaps already
# made are rolled back.
STAGE="$(mktemp -d "${TARGET_REPO_DIR%/}/.epic-creator-stage.XXXXXX")"
# The staging directory also holds the only surviving copy of the previous
# tmp/ and artifacts/ once they are moved aside. Delete it only after a
# successful publication or a fully successful rollback; if rollback fails,
# keep it so the previous trees can be recovered by hand.
KEEP_STAGE=0
cleanup_stage() {
  if [[ "${KEEP_STAGE}" == "1" ]]; then
    echo "ERROR: rollback failed; previous tmp/artifacts may be in ${STAGE}/old. Staging directory kept for manual recovery." >&2
    return 0
  fi
  rm -rf -- "${STAGE}"
}
trap cleanup_stage EXIT
mkdir "${STAGE}/new" "${STAGE}/old"

NAMES=()
for name in tmp artifacts; do
  if [[ -d "${REPO_DIR}/${name}" ]]; then
    cp -R -p "${REPO_DIR}/${name}" "${STAGE}/new/${name}"
    NAMES+=("${name}")
  fi
done

SWAPPED=()
rollback() {
  local n
  for n in ${SWAPPED[@]+"${SWAPPED[@]}"}; do
    rm -rf -- "${TARGET_REPO_DIR}/${n}" || KEEP_STAGE=1
    if [[ -e "${STAGE}/old/${n}" || -L "${STAGE}/old/${n}" ]]; then
      mv -- "${STAGE}/old/${n}" "${TARGET_REPO_DIR}/${n}" || KEEP_STAGE=1
    fi
  done
}
for name in ${NAMES[@]+"${NAMES[@]}"}; do
  if [[ -e "${TARGET_REPO_DIR}/${name}" || -L "${TARGET_REPO_DIR}/${name}" ]]; then
    mv -- "${TARGET_REPO_DIR}/${name}" "${STAGE}/old/${name}" || { rollback; exit 1; }
  fi
  SWAPPED+=("${name}")
  mv -- "${STAGE}/new/${name}" "${TARGET_REPO_DIR}/${name}" || { rollback; exit 1; }
done

case "${ACTION}" in
  completed|skipped) exit 0 ;;
  failed) echo "agent reported failure" >&2; exit 1 ;;
  *) echo "unknown action: ${ACTION}" >&2; exit 1 ;;
esac
