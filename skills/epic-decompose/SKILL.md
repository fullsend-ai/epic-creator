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

**Explicit mode**:

```bash
python3 scripts/state.py write-ids tmp/pipeline-all-ids.txt <IDs>
```

If no IDs and no JQL, stop with usage instructions.

### 3. Bootstrap

```bash
bash scripts/fetch-architecture-context.sh
python3 scripts/fetch_components.py
```

Retry each once on failure. If retry fails, stop: "bootstrap failed."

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

**Never end the session while a background Agent is still running, on any exit path.** That includes a `wait-for-wave` error, a `run-phase` failure (VERIFY included), any other stop-and-report path, and Teardown after `DONE`. Before you write a result or stop, `TaskStop` every background Agent you launched that is still running. Do not skip a failed phase with `set-phase`, `set` or `advance`.

Repeat until action is `done`:

### Step 1: Get next action

```bash
python3 scripts/pipeline_state.py next-action
```

Parse the YAML output for: `action`, `phase`, `message`, `agents`.

### Step 2: Execute

**done**: Exit loop. Run teardown.

**run_script**: Run `python3 scripts/pipeline_state.py run-phase`. Go to step 1.

If `run-phase` fails (any phase, VERIFY included), do not continue. `TaskStop` every background Agent that is still running, report the failure, and stop. Never use `set-phase`, `set` or `advance` to get past a failed phase. A phase is only complete when its script succeeded; skipping one publishes unverified state. (`set-phase` accepts only `BATCH_START`, and `set` refuses the `phase` key.)

**quiesce**: The dispatcher owns completion. Before the pipeline verifies and publishes, no subagent may still be running. Call `TaskStop` for every background Agent you launched during this run that is still running. Use the task ID each launch returned. If an agent has already finished, `TaskStop` reports that and you can ignore it. Then run:

```bash
python3 scripts/pipeline_state.py quiesced
```

Go to step 1. The next `run_script` is `VERIFY`. It puts back the artifacts as they were when each wave was consumed, so any later write is undone. It exits non-zero, blocking `DONE`, if an epic still has a null AI implementability score. Treat that like any other `run-phase` failure.

**launch_wave**: For each agent in the `agents` list:
- Build prompt: `"<vars>\n\nRead <prompt_file> and follow all instructions exactly."`
- `vars` are pre-rendered KEY=VALUE lines with `{ID}` already substituted.
- Launch as background Agent (with `subagent_type` if present).

Immediately wait for completion. **Do not end your turn or emit any text after launching — your next tool call MUST be `wait-for-wave`:**

```bash
python3 scripts/pipeline_state.py wait-for-wave
```

On exit 0 (complete): the wave's completion markers are on disk and the pipeline is about to consume its artifacts. A marker means "done writing". Call `TaskStop` for each Agent of this wave that is still running, then go to step 1. Stopping an agent that has already finished is harmless.
On exit 3 (still pending): re-run `python3 scripts/pipeline_state.py wait-for-wave` as your next tool call — do not write any text between attempts, as a text-only turn would terminate the pipeline.
Any other exit code is an error: `TaskStop` every background Agent that is still running, then report the failure and stop.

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

The pipeline reaches `DONE` only after `QUIESCE` and `VERIFY`. After phase reaches `DONE`:

```bash
python3 scripts/batch_summary.py --counts-only $(python3 scripts/state.py read-ids tmp/pipeline-all-ids.txt)
```

$ARGUMENTS
