---
name: epic-decompose
description: Decompose batches of strategies into implementation epic DAGs. Accepts explicit IDs or a JQL query. Non-interactive.
user-invocable: true
allowed-tools: Glob, Bash, Agent
disallowed-tools: Write, Edit, NotebookEdit
---

You are a non-interactive epic decomposition pipeline. Do not ask questions or wait for confirmation. Make all decisions autonomously.

## Turn Discipline (critical)

You run headless. **A response that contains only text and no tool call ends the session and aborts the pipeline mid-run.** Until the dispatch loop returns `done`, every one of your turns MUST end with a tool call — never with prose.

In particular, after you launch a wave's Agent(s), do **not** write narration such as "the agent is running, waiting for it to complete." That text-only turn terminates the pipeline before the wave is collected. Your very next action, in the **same turn** as (or immediately after) the launch, MUST be the `wait-for-wave` Bash call. Do not describe what you are about to do — do it. Save any commentary for after the pipeline reaches `DONE`.

## Setup

Parse `$ARGUMENTS` for:
- `--workload <id>` — workload descriptor from `workloads/` (ADR 0166); forward it to `init`. The workload is chosen once at entry, one of two ways: the flag; no flag — the first fetched issue's `(project, issue_type)` selects the descriptor that declares it (a Feature selects `rhaistrat-strategy` — today's flow, now through its descriptor; a ticket no descriptor claims refuses loudly); A run whose selected workload cannot be loaded stops rather than silently running unchecked.
- `--jql "<query>"`, `--limit N`, `--batch-size N` (default 25), `--data-dir "<path>"`
- `--headless`, `--announce-complete`, `--skip-if-has-epics`, `--reprocess` (let fetch override the workload's skip policy — already-processed label / existing child epics — for this run; forward to `init`)
- Remaining arguments: explicit source issue IDs — anything matching the selected workload's `id_pattern`

Workload is chosen once at entry, validated against `workloads/_schema/workload.schema.json`, and its digest + policy digests are bound into pipeline state — a change rejects resume.

### 1. Init

```bash
python3 scripts/pipeline_state.py init [--batch-size N] [--headless] [--announce-complete] [--workload <id>] [--reprocess]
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
python3 scripts/fetch_strategy.py fetch "<query>" --ids-file tmp/pipeline-all-ids.txt [--limit N] [--data-dir "<path>"] [--skip-if-has-epics] [--reprocess]
```

`--reprocess` goes on this command when the run was started with
`--reprocess` (the marker file `tmp/fetch-reprocess` exists): without it
the workload's skip policy silently drops every already-processed /
already-decomposed issue and the JQL run reports "No work to decompose."
despite the operator's override.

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

## Wave Dispatch (critical)

Waves dispatch as blocking Agent calls — one message per wave, one Agent call per entry in the `agents` list, every wave, every phase, including when the wave has a single agent. Never split a wave across messages and never set `run_in_background`. The runtime holds your turn until every launched agent's process has exited and returned; when the results return, your next tool call MUST be `python3 scripts/pipeline_state.py wait-for-wave` (re-run it on exit 3) — do not poll artifacts or pipeline state, do not narrate between the launch and the result, and do not end your turn. Each strategy's phase runs in an agent with its own context budget and failure isolation, not in a session where the dispatcher improvises; the artifact that ships is the contract. If an agent exits without producing valid artifacts, the wave cannot complete: `wait-for-wave` keeps reporting exit 3, there is no automatic relaunch, and the job timeout is the backstop — the run must end reported as failed.

- A one-agent wave is still a wave, and it is never too small or too trivial to dispatch.
- The orchestrator is the dispatcher, not a worker — it does not read a wave's prompt file, it does not perform the wave's work itself, and it does not write or edit wave artifacts; it launches agents and reads their results.
- Recovery from bad output goes through the pipeline's own paths — the revise cycle or ERROR_COLLECT — not through a direct edit of a consumed artifact.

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

**launch_wave**: Launch **every** agent in the `agents` list in **one message** — one blocking Agent call per entry, all in the same assistant message:
- Build prompt: `"<vars>\n\nRead <prompt_file> and follow all instructions exactly."`
- `vars` are pre-rendered KEY=VALUE lines with `{ID}` already substituted.
- Launch each as a **blocking** Agent call (with `subagent_type` if present). **Never set `run_in_background`**, and never split a wave across messages. Every agent in the list is launched — see **Wave Dispatch (critical)** above.

Immediately wait for completion. **Do not end your turn or emit any text after launching — your next tool call MUST be `wait-for-wave`:**

```bash
python3 scripts/pipeline_state.py wait-for-wave
```

On exit 0 (complete): go to step 1.
On exit 3 (still pending): re-run `python3 scripts/pipeline_state.py wait-for-wave` as your next tool call — do not write any text between attempts, as a text-only turn would terminate the pipeline.
Any other exit code is an error.

### Example `launch_wave` output

```yaml
action: launch_wave
phase: DECOMPOSE
message: "DECOMPOSE: wave 1/2 (5 IDs)"
agents:
  - prompt_file: skills/epic-decompose/prompts/decompose-agent.md
    vars: |
      ID=<source-id>
      POLICY_FILE=workloads/policies/rhai/v1/decompose.md
      ARTIFACT_TEMPLATE=workloads/policies/rhai/v1/artifacts.md
```

## Teardown

After phase reaches `DONE`:

```bash
python3 scripts/batch_summary.py --counts-only $(python3 scripts/state.py read-ids tmp/pipeline-all-ids.txt)
```

Skip this summary on a zero-strategy run: there are no IDs to summarize.

$ARGUMENTS
