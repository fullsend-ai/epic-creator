#!/usr/bin/env python3
"""Write agent-result.json from settled pipeline state.

The dispatcher runs this after the pipeline is terminal. Content is fully
determined by the pipeline state — the model doesn't get to invent a
summary, claim an outcome, or list fake errors.

- `action` is `completed` only when the task is set and the state's phase
  is DONE; `failed` otherwise.
- writes to $FULLSEND_OUTPUT_DIR/agent-result.json, or ./agent-result.json
- exit codes: 0 = file written; 1 = could not write output
"""

import json
import os
import sys

import yaml


def _load_state():
    path = "tmp/pipeline-state.yaml"
    if not os.path.exists(path):
        return None, None             # no state at all: nothing to resume
    try:
        with open(path) as f:
            state = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        print(f"write_agent_result: {path} is unreadable: {e}",
              file=sys.stderr)
        return None, f"Pipeline state is unreadable: {e}"
    if not isinstance(state, dict):
        print(f"write_agent_result: {path} is malformed", file=sys.stderr)
        return None, "Pipeline state is malformed (not a mapping)"
    return state, None


def build_result(state, state_err, task):
    if not task.strip():
        return {"action": "failed",
                "pipeline": "epic-decompose",
                "summary": "No task provided. Nothing to execute.",
                "errors": ["No task provided."]}
    if state is None:
        return {"action": "failed",
                "pipeline": "epic-decompose",
                "summary": "No pipeline state found. Nothing to report.",
                "errors": [state_err or "No pipeline state found."]}
    phase = state.get("phase", "UNKNOWN")
    if phase == "DONE":
        return {"action": "completed",
                "pipeline": "epic-decompose",
                "summary": "epic-decompose reached DONE",
                "errors": []}
    return {"action": "failed",
            "pipeline": "epic-decompose",
            "summary": f"epic-decompose did not reach DONE (phase={phase})",
            "errors": []}


def main():
    task = os.environ.get("FULLSEND_TASK", "")
    state, state_err = _load_state()
    result = build_result(state, state_err, task)

    out_dir = os.environ.get("FULLSEND_OUTPUT_DIR", ".")
    try:
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, "agent-result.json")
        with open(out_path, "w") as f:
            f.write(json.dumps(result, indent=2, sort_keys=False) + "\n")
    except OSError as e:
        print(f"write_agent_result: could not write output: {e}",
              file=sys.stderr)
        sys.exit(1)
    print(out_path)


if __name__ == "__main__":
    main()
