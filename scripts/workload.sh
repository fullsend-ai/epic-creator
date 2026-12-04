#!/usr/bin/env bash
# Load workload descriptor and export POLICY_FILE for the stage.
# Usage: eval "$(./scripts/workload.sh --workload rhai-initiative --stage decompose)"
set -euo pipefail
WORKLOAD="${1:-}"
STAGE="${2:-decompose}"
# Minimal stub: resolves POLICY_FILE from workloads/<id>.yaml planning.<stage>
# Full loader (validation, digest binding) follows in next commit.
echo "export POLICY_FILE=workloads/policies/rhai/v1/${STAGE}.md"
