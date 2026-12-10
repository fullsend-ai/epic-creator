#!/usr/bin/env bash
# Spike (#85 competing design): log the raw SubagentStop payload.
# Verified firing per-runner before any completion logic is built on it.
# Writes to artifacts/subagent-stop/ so eval case uploads capture it.
set -uo pipefail
project="${CLAUDE_PROJECT_DIR:-$PWD}"
out="$project/artifacts/subagent-stop"
mkdir -p "$out" "$project/tmp/subagent-stop"
stamp="$(date -u +%Y%m%dT%H%M%S)%N"
n=0
while [ -e "$out/$stamp.$n.json" ]; do n=$((n+1)); done
cat > "$out/$stamp.$n.json"
cp "$out/$stamp.$n.json" "$project/tmp/subagent-stop/$stamp.$n.json"
