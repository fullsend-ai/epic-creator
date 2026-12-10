---
name: epic-decompose
description: Decompose batches of RHAISTRAT strategies into implementation epic DAGs. Accepts explicit IDs or a JQL query. Non-interactive.
user-invocable: true
allowed-tools: Glob, Bash, Agent, TaskStop
---

You are a non-interactive epic decomposition pipeline. Do not ask questions or wait for confirmation. Make all decisions autonomously.

## Turn Discipline (critical)

You run headless. **A response that contains only text and no tool call ends the session and aborts the pipeline mid-run.** Until the dispatch loop returns `done`, every one of your turns MUST end with a tool call — never with prose.

In particular, after you launch a wave's Agent(s), do **not** write narration such as "the agent is running, waiting for it to complete." That text-only turn terminates the pipeline before the wave is collected. Your very next action, in the **same turn** as (or immediately after) the launch, MUST be the `wait-for-wave` Bash call. Do not describe what you are about to do — do it. Save any commentary for after the pipeline reaches `DONE`.

## Wave Dispatch (critical)

**Wave work is never executed inline.** Every agent in a `launch_wave` action MUST be launched as its own Agent call — one Agent call per entry in the `agents` list, every wave, every phase, including when the wave has a single agent. You are the dispatcher, not a worker. Doing the work yourself is forbidden even when it looks faster or simpler.

Specifically, the dispatcher MUST NOT:
- read a wave's `prompt_file` and follow its instructions itself;
- write, edit, or set frontmatter on any wave artifact yourself (`artifacts/strat-tasks/`, `artifacts/repo-resolution/`, `artifacts/epic-tasks/`, `artifacts/epic-reviews/`) — the launched agents produce these, plus whatever `pipeline_state.py` writes through its own commands;
- run a phase agent's scripts on its behalf in place of launching it.

An inlined wave violates the pipeline's execution contract (each strategy's phase runs in its own agent, collected by `wait-for-wave`), so it is a protocol failure even if the artifacts look right. After launching a wave's Agent(s), your next tool call is `wait-for-wave` — never any work of the wave itself.

## Setup

Parse `$ARGUMENTS` for:
- `--jql "<query>"`, `--limit N`, `--batch-size N` (default 25), `--data-dir "<path>"`
- `--headless`, `--announce-complete`, `--reprocess`, `--skip-if-has-epics`
- Remaining arguments: explicit RHAISTRAT IDs

### 1. Init

```bash
python3 scripts/pipeline_state.py init [--batch-size N] [--headless] [--announce-complete]
```

When `EPIC_CREATOR_REPOSITORY_MODE=true` (ADR-0176), init also loads the
resolution sources declared in `config/resolver.yaml` (or reuses the ones the
host pre-script already loaded) and the pipeline runs a `RESOLVE_REPOSITORIES`
phase — one resolve agent per strategy, before decomposition — so every epic
carries a verified repository assignment. When the flag is unset or `false`,
none of this happens and the sequence is the legacy one.

### 2. IDs

**JQL mode** (`--jql`):

```bash
python3 scripts/fetch_strategy.py fetch "<query>" --ids-file tmp/pipeline-all-ids.txt [--limit N] [--data-dir "<path>"] [--skip-if-has-epics]
```

Print `[DECOMPOSE] JQL: <jql>` from stderr output.

If fetching fails, stop the run and report the script's error.

**Zero strategies**: if the fetch succeeded but selected nothing (it printed
`No work to decompose.` and `tmp/pipeline-all-ids.txt` is empty, e.g. every
strategy was skipped by `--skip-if-has-epics`), skip Bootstrap and batching
and go straight to the report:

```bash
python3 scripts/pipeline_state.py set-phase REPORT
```

Then run the Dispatch Loop as usual: it returns `run_script` for `REPORT`,
which writes a run report with `total: 0` and `results: []`, and then `done`.
Never set the phase to `DONE` yourself and never write the report by hand.
This path is only for a successful fetch; a failed fetch still stops the run.

**Explicit mode**:

```bash
python3 scripts/state.py write-ids tmp/pipeline-all-ids.txt <IDs>
```

If no IDs and no JQL, stop with usage instructions.

### 3. Bootstrap

```bash
bash scripts/bootstrap.sh
```

One entry point for every launcher: it loads the resolver sources when
repository mode needs them, then fetches the architecture context and the
component list, honoring `EPIC_SKIP_BOOTSTRAP` and
`EPIC_SKIP_COMPONENT_FETCH` when a launcher already prepared either.

Retry once on failure. If the retry fails, stop: "bootstrap failed."

### 4. Resume check + batch

Read all IDs: `python3 scripts/state.py read-ids tmp/pipeline-all-ids.txt`

Split into batches of `batch_size`. Write each:

```bash
python3 scripts/state.py write-ids tmp/pipeline-batch-1-ids.txt <batch_1_IDs>
python3 scripts/state.py write-ids tmp/pipeline-batch-2-ids.txt <batch_2_IDs>
```

Start the pipeline:

```bash
python3 scripts/pipeline_state.py set total_batches=<M>
python3 scripts/pipeline_state.py set-phase BATCH_START
```

## Dispatch Loop

Repeat until action is `done`:

### Step 1: Get next action

```bash
python3 scripts/pipeline_state.py next-action
```

Parse the YAML output for: `action`, `phase`, `message`, `agents`.

### Step 2: Execute

**done**: Exit loop. Run teardown.

**run_script**: Run `python3 scripts/pipeline_state.py run-phase`. Go to step 1.

**launch_wave**: For each agent in the `agents` list:
- Build prompt: `"<vars>\n\nRead <prompt_file> and follow all instructions exactly."`
- `vars` are pre-rendered KEY=VALUE lines with `{ID}` already substituted.
- Launch as background Agent (with `subagent_type` if present).
- Never do the agent's work inline instead of launching it (see Wave Dispatch) — not even for a one-agent wave.

Immediately wait for completion. **Do not end your turn or emit any text after launching — your next tool call MUST be `wait-for-wave`:**

```bash
python3 scripts/pipeline_state.py wait-for-wave
```

The wave is complete only when every launched agent's **process has exited** — the pipeline's `SubagentStop` hook writes one receipt per exited agent, and `wait-for-wave` waits for those receipts, not for artifact markers. An exited agent cannot write any more, so the artifacts are final; and only the hook writes receipts, so you cannot forge a wave's completion. One honest boundary: the receipts live in the workspace, so the mechanism is cooperative synchronization — a dispatcher that *deliberately* fabricates a receipt file is outside what the pipeline can prevent, exactly like the seal-less artifact tree it replaces; the protection is against doing the work inline and forging the marker, not against a hostile actor with write access.

On exit 0 (wave complete): go to step 1.
On exit 3 (still waiting): re-run `python3 scripts/pipeline_state.py wait-for-wave` as your next tool call — do not write any text between attempts, as a text-only turn would terminate the pipeline.
On exit 4 (wave timeout — 1h by default, `EPIC_WAVE_TIMEOUT` overrides): `TaskStop` that wave's agents that are still running, then go to step 1 — `next-action` routes the incomplete strategies through the pipeline's retry cycle. **Never do their work yourself.**
Any other exit code is an error.

`next-action` refuses (exit 1, naming the outstanding IDs) to advance or relaunch while a dispatched wave has not been collected — i.e. while any launched agent has no exit receipt and was not routed after a timeout. If you see that refusal, run `wait-for-wave`; artifacts alone never release a wave.

### Example `launch_wave` output

```yaml
action: launch_wave
phase: DECOMPOSE
message: "DECOMPOSE: wave 1/2 (5 IDs)"
agents:
  - prompt_file: skills/epic-decompose/prompts/decompose-agent.md
    vars: |
      ID=RHAISTRAT-1234
```

## Teardown

After phase reaches `DONE`:

```bash
python3 scripts/batch_summary.py --counts-only $(python3 scripts/state.py read-ids tmp/pipeline-all-ids.txt)
```

Skip this summary on a zero-strategy run: there are no IDs to summarize.

$ARGUMENTS
