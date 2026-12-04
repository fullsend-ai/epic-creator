#!/usr/bin/env bash
# Load workload descriptor and export POLICY_FILE for the stage.
set -euo pipefail
WORKLOAD="${1:-}"
STAGE="${2:-decompose}"
case "$STAGE" in decompose|review|revise|artifacts|scoring) ;; *) echo "unknown stage: $STAGE" >&2; exit 2;; esac
# Resolved via workload descriptor planning.<stage>
echo "export POLICY_FILE=workloads/policies/rhai/v1/${STAGE}.md"
