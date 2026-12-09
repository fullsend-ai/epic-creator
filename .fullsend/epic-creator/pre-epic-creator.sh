#!/usr/bin/env bash
# Host-side bootstrap, run before the sandbox exists.
#
# The steps and their order live in scripts/bootstrap.sh, the single entry
# point every launcher calls — see its header for what each step needs and
# which skip flags a launcher may set.
set -euo pipefail

: "${TARGET_REPO_DIR:?TARGET_REPO_DIR must be set}"
echo "epic-creator pre-script: bootstrapping ${TARGET_REPO_DIR}"

cd -- "${TARGET_REPO_DIR}"
bash scripts/bootstrap.sh
echo "epic-creator pre-script: complete"
