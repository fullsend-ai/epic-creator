#!/usr/bin/env python3
"""SubagentStop hook: write a wave-completion receipt when an agent exits.

The dispatcher's wait-for-wave waits for these receipts instead of artifact
markers, so a wave completes only when its agents' processes have actually
exited — an agent cannot write artifacts after its process ends, and the
dispatcher cannot forge a receipt: only this hook, registered for the
SubagentStop event, writes them.

Contract: one empty file per exited agent at
    tmp/pipeline-finished/<poll_phase>/<RHAISTRAT-ID>
Attribution parses the subagent's transcript for the two things its prompt
always carries: the strategy ID (`ID=RHAISRAT-…` from the wave vars) and the
phase prompt file. Unattributable exits go to
    tmp/pipeline-finished/unattributed/<agent_id>.json
and never satisfy a wave. A one-line diagnostic log is appended to
    tmp/subagent-stop.log
The hook must never fail the session: all errors are logged and swallowed.
"""

import json
import os
import re
import sys

POLL_PHASE_BY_PROMPT = {
    "fetch-agent.md": "fetch",
    "resolve-agent.md": "resolve_repositories",
    "decompose-agent.md": "decompose",
    "review-agent.md": "review_decomp",
    "revise-agent.md": "revise_decomp",
}
ID_RE = re.compile(r"ID=(RHAISTRAT-\d+)")
PROMPT_RE = re.compile(r"([a-z-]+)-agent\.md")


def _log(root, line):
    try:
        with open(os.path.join(root, "tmp", "subagent-stop.log"), "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def main():
    root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    try:
        payload = json.load(sys.stdin)
    except Exception as e:  # noqa: BLE001 — the hook must never crash
        _log(root, f"unparsed payload: {e}")
        return
    agent_id = payload.get("agent_id") or "unknown"
    event = payload.get("hook_event_name", "SubagentStop")

    strat_id = None
    poll_phase = None
    transcript = payload.get("agent_transcript_path")
    text = ""
    try:
        with open(transcript, "rb") as f:
            # The prompt is in the subagent's first message.
            text = f.read(512_000).decode("utf-8", errors="replace")
    except OSError:
        pass
    id_m = ID_RE.search(text)
    if id_m:
        strat_id = id_m.group(1)
    prompt_m = PROMPT_RE.search(text)
    if prompt_m:
        poll_phase = POLL_PHASE_BY_PROMPT.get(prompt_m.group(0))

    if not strat_id or not poll_phase:
        out_dir = os.path.join(root, "tmp", "pipeline-finished",
                               "unattributed")
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, f"{agent_id}.json"), "w") as f:
            json.dump(payload, f, indent=1, sort_keys=True)
        _log(root, f"{event} agent={agent_id} unattributed")
        return

    receipt = os.path.join(root, "tmp", "pipeline-finished", poll_phase,
                           strat_id)
    os.makedirs(os.path.dirname(receipt), exist_ok=True)
    with open(receipt, "w"):
        pass
    _log(root, f"{event} agent={agent_id} {poll_phase} {strat_id}")


if __name__ == "__main__":
    main()
