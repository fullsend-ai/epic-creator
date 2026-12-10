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
`set-phase REPORT` is guarded: it succeeds only straight after `init`, and only
when `tmp/pipeline-all-ids.txt` exists and is empty.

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

**The dispatcher owns subagent completion.** A completion marker means "done writing", but the agent process can keep running and rewrite artifacts after the pipeline has consumed them. So:

- Stop each wave's agents with `TaskStop` as soon as `wait-for-wave` exits 0 (see below). Keep the task ID each Agent launch returns.
- **Never end the session while a background Agent is still running, on any exit path**: a `wait-for-wave` error, a `next-action` or `run-phase` failure, any other stop-and-report path, and Teardown after `DONE`. Before you stop, `TaskStop` every background Agent you launched that is still running. Stopping an agent that already finished is harmless; ignore that result.
- Never get past a failed step with `set-phase`, `set` or `advance`. `set-phase` accepts only `BATCH_START` (and the guarded zero-strategy `REPORT` above), and `set` refuses the `phase` key.

Before `DONE`, the pipeline compares the artifacts with the hashes it recorded when each phase was consumed and checks that no epic with a signal block has a null AI implementability score. On any mismatch `next-action` exits 1 with `late writer detected`. That means a writer modified the validated artifacts after the last phase was consumed, or the manifest is stale. Report it and stop; do not restore, re-run or skip anything. Three limits to know: a write that lands before a consumption's hash pass is absorbed into the baseline the consumption creates (the backstop only sees writes after the last consumption); sealing happens only in runs that reach DONE, so a sealed tree means "this run finished", never "these files were re-verified"; and the Wave Dispatch / TaskStop rules are prompt-level — nothing in the pipeline can detect an inlining dispatcher, the seal strips owner-write only, and root or group/other writers bypass it. After the check passes, the artifact directories are sealed read-only.

Repeat until action is `done`:

### Step 1: Get next action

```bash
python3 scripts/pipeline_state.py next-action
```

Parse the YAML output for: `action`, `phase`, `message`, `agents`.

### Step 2: Execute

**done**: Exit loop. Run teardown.

**run_script**: Run `python3 scripts/pipeline_state.py run-phase`. Go to step 1. If it fails, `TaskStop` every background Agent still running, report the failure and stop.

**launch_wave**: For each agent in the `agents` list:
- Build prompt: `"<vars>\n\nRead <prompt_file> and follow all instructions exactly."`
- `vars` are pre-rendered KEY=VALUE lines with `{ID}` already substituted.
- Launch as background Agent (with `subagent_type` if present).
- Never do the agent's work inline instead of launching it (see Wave Dispatch) — not even for a one-agent wave.

Immediately wait for completion. **Do not end your turn or emit any text after launching — your next tool call MUST be `wait-for-wave`:**

```bash
python3 scripts/pipeline_state.py wait-for-wave
```

On exit 0 (complete): the wave's markers are on disk and the pipeline is about to consume its artifacts. Call `TaskStop` for each Agent of this wave that is still running, then go to step 1.
On exit 3 (still pending): re-run `python3 scripts/pipeline_state.py wait-for-wave` as your next tool call — do not write any text between attempts, as a text-only turn would terminate the pipeline.
Any other exit code is an error: `TaskStop` every background Agent still running, then report the failure and stop.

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

After phase reaches `DONE`, `TaskStop` any background Agent still running, then:

```bash
python3 scripts/batch_summary.py --counts-only $(python3 scripts/state.py read-ids tmp/pipeline-all-ids.txt)
```

Skip this summary on a zero-strategy run: there are no IDs to summarize.

$ARGUMENTS
