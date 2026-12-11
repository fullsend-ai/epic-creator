Closes #85. Supersedes #89 and #130 — both close unmerged, by design.

## What this is

The third design for #85, landed after the spike documented in [#85 (comment)](https://github.com/fullsend-ai/epic-creator/issues/85#issuecomment-7627889960): **wave completion becomes a process fact, not a file state.** One wave = ONE assistant message containing N blocking Agent calls. The runtime holds the dispatcher's turn until every launched agent's process has exited and returned; an exited agent cannot write, so the artifacts are final when the results arrive. The `wait-for-wave` command, the artifact-marker barrier, the exit-3 re-run protocol, and every gate that polices the dispatcher's idle turns are **deleted** — the #104 failure window (did a 90-second-idle dispatcher do the work itself) stops existing rather than being detected.

Why this is sound where the family's April-2026 background-only invariant stood: that invariant's real goal was **orchestrator context isolation** (a blocking Task result inlines child output into the dispatcher's context). The spike measured that a blocking result is the child's final message plus a ~60-token trailer — so the per-agent `DONE {ID}` final-message contract (added to all five agent prompts) preserves the isolation while removing the idle turns. `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` makes it runtime-enforced, not prompt-hoped (spike: a `run_in_background: true` call still blocked).

Closes #104 with it: there is no marker left to forge and no turn left to forge it in.

Why not #89 / #130, given both are fully reviewed: waiving sunk evidence, #89's manifest detects within the sandbox where the dispatcher can touch it; #130's receipt state machine prevents what blocking makes impossible — at the cost of ~1,000 lines of new state that needed three review rounds of real bug fixes. Post-hoc coverage stays with the host-side publisher, which no agent can reach.

## What's in the diff

- **`skills/epic-decompose/SKILL.md`, `CLAUDE.md`, prompts**: blocking-wave protocol (one message, never `run_in_background`, `next-action` after results); `DONE {ID}` contract in all five agent prompts; eval judge prose (`eval/epic-decompose.yaml`, `eval/epic-decompose.md`) re-based onto the new discipline so judges grade the protocol this PR ships.
- **`scripts/pipeline_state.py`**: `wait-for-wave` command and polling plumbing deleted; wave sizing is now `min(batch_size, CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS)` — the runtime rejects over-cap launches with a typed do-not-retry error, and today's defaults (batch 25 vs cap 20) would have tripped it every full batch; **phase-entry freshness anchor** — `check_id` counts an artifact older than the current phase's entry as pending, so revise/re-review cycles can never advance on a previous cycle's file (the rfe-creator AISDSC-33 lesson; the exact class the 5-of-952 lifetime audit rows documented — see the issue comment).
- **`.fullsend/epic-creator/publish-run-report.py`**: a host-side **epic-count gate** at the publication boundary — a decomposition claiming more/fewer epics than the tree carries (the case-002 deletion shape) refuses to publish. Deliberately not inside `build_row`, which stays byte-identical to the agent-writable generator copy the pin tests hold.
- **Knobs in both runners' reach**: `.claude/settings.json` `env` (legacy claude-direct job) and both fullsend harness yamls (prod + eval profiles). No epic-decomposer changes anywhere.
- Tests: freshness floor, cap math, stamp semantics, publish-gate refusal (deletion case), plus all fixture trees made count-consistent. **945 passed** before push.

## Accepted residuals (decisions, review these consciously)

1. A genuinely hung agent costs its run: nothing below the job timeout kills it (spike: 20-minute hang waited out cleanly, dispatcher silent throughout). Recovery = alert + the next idempotent scheduled run. In prefetch-adjacent terms: we traded in-band bounded retry for structural impossibility of deviation.
2. Recovery turns (an agent returned an error or a non-`DONE` result) remain governed by the never-inline prompt rules plus the existing per-strategy error-retry. That window is minutes per run, not the every-90-seconds surface async had.

## Testing

- Local suite: 945 passed (every pre-existing fixture repaired to the new contract, not skipped).
- Spike (runtime evidence in the linked issue comment): sandbox image digest == the CI pin, Claude Code 2.1.260 via Vertex, opus-4-6 — concurrency, result economy, knob enforcement, cap rejection, and a 20-minute hung-child wave all measured.
- Not yet run (next, after review settles): the full 30-case eval suite and a `decompose-epics-fullsend-dry` against this branch.
