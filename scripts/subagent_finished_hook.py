#!/usr/bin/env python3
"""SubagentStop hook: write a wave-completion receipt when an agent exits.

The dispatcher's wait-for-wave waits for these receipts instead of artifact
markers, so a wave completes only when its agents' processes have actually
exited — an agent cannot write artifacts after its process ends, and the
dispatcher cannot forge a receipt: only this hook, registered for the
SubagentStop event, writes them.

Contract: one empty file per exited agent at
    tmp/pipeline-finished/<poll_phase>/<wave_gen>/<RHAISTRAT-ID>
The wave generation scopes receipts to the launch that carried it in its
prompt (`ID=` and `WAVE=` come from the wave vars; the prompt-file name
gives the poll phase), so an exit from an older wave can never release the
current one. Attribution reads ONLY the subagent's first user message —
never later tool output or assistant text, which can legitimately discuss
other strategies. Unattributable exits go to
    tmp/pipeline-finished/unattributed/<agent_id>.json
and never satisfy a wave. A one-line diagnostic log is appended to
    tmp/subagent-stop.log

Invariants the design relies on: this is the ONLY SubagentStop hook and it
never blocks the stop decision — a blocking stop hook could resume an agent
whose receipt is already published, which would be unsound. The hook must
never fail the session: every error path logs and returns 0.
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
WAVE_RE = re.compile(r"WAVE=(\d+)")
PROMPT_RE = re.compile(r"([a-z-]+)-agent\.md")
SAFE_AGENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _log(root, line):
    try:
        with open(os.path.join(root, "tmp", "subagent-stop.log"), "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _first_user_text(transcript_path):
    """The subagent's launch prompt: the FIRST user message only."""
    try:
        with open(transcript_path, "rb") as f:
            first = f.readline()
        record = json.loads(first)
    except (OSError, ValueError, TypeError):
        return ""
    if not isinstance(record, dict):
        return ""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        return " ".join(
            block.get("text", "") for block in content
            if isinstance(block, dict))
    return content if isinstance(content, str) else ""


def main():
    root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    try:
        payload = json.load(sys.stdin)
    except Exception as e:  # noqa: BLE001 — the hook must never crash
        _log(root, f"unparsed payload: {e}")
        return
    if not isinstance(payload, dict):
        _log(root, "payload is not an object")
        return
    raw_agent_id = payload.get("agent_id")
    # The id names a file under tmp/: accept only a filename-safe value so a
    # traversal or absolute id cannot escape the unattributed directory.
    agent_id = (raw_agent_id if isinstance(raw_agent_id, str)
                and SAFE_AGENT_ID_RE.fullmatch(raw_agent_id) else "unknown")
    event = payload.get("hook_event_name", "SubagentStop")

    transcript = payload.get("agent_transcript_path")
    text = (_first_user_text(transcript)
            if isinstance(transcript, str) else "")

    id_m = ID_RE.search(text)
    wave_m = WAVE_RE.search(text)
    prompt_m = PROMPT_RE.search(text)
    poll_phase = (POLL_PHASE_BY_PROMPT.get(prompt_m.group(0))
                  if prompt_m else None)
    if not (id_m and wave_m and poll_phase):
        out_dir = os.path.join(root, "tmp", "pipeline-finished",
                               "unattributed")
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, f"{agent_id}.json"), "w") as f:
            json.dump(payload, f, indent=1, sort_keys=True)
        _log(root, f"{event} agent={agent_id} unattributed")
        return

    receipt = os.path.join(root, "tmp", "pipeline-finished", poll_phase,
                           wave_m.group(1), id_m.group(1))
    os.makedirs(os.path.dirname(receipt), exist_ok=True)
    with open(receipt, "w"):
        pass
    _log(root, f"{event} agent={agent_id} {poll_phase}"
              f" {id_m.group(1)} wave={wave_m.group(1)}")


if __name__ == "__main__":
    main()
