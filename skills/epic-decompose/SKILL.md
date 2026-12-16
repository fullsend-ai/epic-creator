---
name: epic-decompose
description: Decompose batches of RHAISTRAT strategies into implementation epic DAGs. Accepts explicit IDs or a JQL query. Non-interactive.
user-invocable: true
allowed-tools: Glob, Bash, Agent
disallowed-tools: Write, Edit, NotebookEdit
---

You are a non-interactive epic decomposition pipeline. Do not ask questions or wait for confirmation. Make all decisions autonomously.

## Turn Discipline (critical)

You run headless. **A response that contains only text and no tool call ends the session and aborts the pipeline mid-run.** Until the dispatch loop returns `done`, every one of your turns MUST end with a tool call — never with prose.

In particular, do **not** write narration such as "the agent is running, waiting for it to complete." Waves are dispatched as blocking Agent calls (see Dispatch Loop): once you emit a wave, the runtime holds your turn until every launched agent's process has exited — you cannot and must not act in between. When the results return, your next tool call MUST be `python3 scripts/pipeline_state.py next-action`. Do not describe what you are about to do — do it. Save any commentary for after the pipeline reaches `DONE`.

## Wave Dispatch (critical)

Waves dispatch as blocking Agent calls — one message per wave, one Agent call per entry in the `agents` list, every wave, every phase, including when the wave has a single agent. Never split a wave across messages and never set `run_in_background`. The runtime holds your turn until every launched agent's process has exited and returned; when the results return, your next tool call MUST be `python3 scripts/pipeline_state.py next-action` — do not poll artifacts or pipeline state, and do not narrate between the launch and the result.

Each strategy's phase runs in an agent with its own context budget, its own effort, and failure isolation — an error row and a bounded relaunch if something goes wrong, not a session that strands the rest of the batch. The artifact that ships is the contract.

- A one-agent wave is still a wave, and it is never too small or too trivial to dispatch.
- Do not read a wave's prompt file; the agents get it — you build the call from the vars and the path.
- Recovery from bad output goes through the pipeline's own paths — relaunch, revise, or withholding the strategy as an error row — not through a direct edit of a consumed artifact.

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

**launch_wave**: Launch **every** agent in the `agents` list in **one message** — one Agent call per entry, all in the same assistant message:
- Build prompt: `"<vars>\n\nRead <prompt_file> and follow all instructions exactly."`
- `vars` are pre-rendered KEY=VALUE lines with `{ID}` already substituted.
- Launch each as a **blocking** Agent call (with `subagent_type` if present). **Never set `run_in_background`**, and never split a wave across messages.
- Every agent in the list is launched — see **Wave Dispatch (critical)** above.

The wave completes when every launched agent's **process has exited and returned its result to you** — the runtime holds your turn until then, so there is nothing to poll and no marker to wait for. An exited agent cannot write any more, so the artifacts are final when the results return; do not trust artifact files at any earlier point. An agent that fails or stops early produces no valid artifacts — the artifacts stay authoritative, and `next-action` relaunches what is pending (capping any strategy at 3 launches per phase, recording it as an error row for the error-collection retry). When the results are back, go to step 1: `next-action` re-verifies the artifacts (including a freshness check that this cycle's agents produced them in the revisiting phases), relaunches what failed, and advances.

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
