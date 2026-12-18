## Step 1: Read Context

1. Read the review file — focus on the `issues` list in frontmatter and the criterion details in the body
2. Read the strategy file for reference
3. Read the decomposition summary
4. Read all epic files matching `artifacts/epic-tasks/{ID}-E*.md`

## Step 2: Apply Corrections

**Only fix issues the reviewer identified.** If a criterion scored full points, don't touch it. Never rewrite the entire decomposition from scratch.

If the review passed all criteria with no issues to fix, skip to Step 4.

### Creating a new epic file

Every correction below that adds, splits out, or re-splits an epic creates a new `artifacts/epic-tasks/{ID}-ENNN.md` file. Never write YAML frontmatter yourself, on a new or an existing file, not even a placeholder: no `---` block in a heredoc, `python3 -c`, or file-write tool. Create each new epic file in two steps, the same as the decompose policy's Step 8b:

1. Write the body only — Title, Description, Scope, Acceptance Criteria, HLR Traceability — with no `---` delimiters and no `epic_id:`/`title:` keys at the top. Signal rationales go in the separate `{ID}-ENNN-ai-signals.md` file, as for existing epics.
2. Set all frontmatter with `python3 scripts/frontmatter.py set` on that file (e.g. `python3 scripts/frontmatter.py set artifacts/epic-tasks/{ID}-E008.md epic_id="{ID}-E008" title="<epic title>" parent_strat="{ID}" component="<canonical name>" team="<owner team>" type=Implementation priority=P0 dependencies="..." ai_signals.<signal>=<value> ...`; an Investigation epic sets `type=Investigation` and `investigation_signals.<signal>=<value>` instead). Run `python3 scripts/frontmatter.py schema epic-task` for the full field list. The script adds the frontmatter and keeps the body you wrote.

**Conditional branch epics keep their `-BRANCH-<letter>-` infix** — a correction creating a branch epic writes `{ID}-BRANCH-<letter>-ENNN.md`, never `{ID}-ENNN.md` — and additionally sets `branch=<letter>` and `gated_by={ID}-<gate-Investigation>` (which must also be in its `dependencies`) plus `gate_failure_impact` as described in the "Conditional decomposition (when applicable)" section of the decompose policy. The same body-first-then-`frontmatter.py set` flow applies; a branch epic written without those fields is silently dropped instead of being created as a branch. Never rename a branch file to the main-plan shape: `submit.py` treats non-branch files as standalone Jira issues.

For each issue in the review's `issues` list, apply the appropriate correction:

### HLR Coverage issues
- **Missing HLR mapping**: Find the unmapped HLR in the strategy. Either add it to an existing epic's "HLR Traceability" section (if it fits that epic's scope) or create a new epic to cover it.
- **Priority inheritance error**: Adjust the priority field of prerequisite epics. An epic that transitively enables P0 work must be P0.

### DAG Coherence issues
- **Unjustified blocking edge**: Remove that one dependency from the downstream epic's `dependencies` list. Verify the edge isn't required by any DAG construction rule before removing. **Never clear an epic's whole `dependencies` list to resolve a single edge** — remove only the specific edge the review identified, leaving every rule-mandated edge (Investigation gates, onboarding chains, docs ordering) intact.
- **Missing blocking edge**: Add the dependency. Verify it's justified by a construction rule. **Missing Rule 6 onboarding edge** (the review says a general implementation of component X does not depend on X's `repo-onboarding` epic): add the `repo-onboarding` epic id to that general implementation's `dependencies` — this edge is rule-mandated (the code is written into the repo onboarding creates). Add it to every general implementation epic of the SAME component, and to no other epic.
- **Circular dependency**: Break the cycle by removing the least-justified edge.

### Epic Boundary issues
- **Implementation epic assigned a Staff-Engineer-excluded component** (the review says the Staff Engineer Input rules out changing component X but an Implementation epic has `component: X`): **reassign the component** — set the epic's `component` (and `team`, if ownership follows) to the component whose code actually changes, per the mechanism the Staff Engineer Input names (e.g. KEDA ScaledObjects managed by the platform → the canonical component that manages them, from `.context/rhai-components.txt`). Add the excluded component's passivity as an acceptance criterion on the epic. Do NOT delete the epic, drop its HLR coverage, or retype it — only the component (and team) fields change. Investigation epics keep the excluded component.
- **Triage inconsistency** (`triage: below-threshold` or `docs-only` with `epic_count > 1`): The decomposer applied multi-epic logic after triage should have stopped the flow. Merge all epics back into a single epic `{ID}-E001.md`. Combine the scope, acceptance criteria, and HLR traceability from all existing epics into the single file. Delete the extra epic files and their AI signal files. Update the decomposition summary to reflect `epic_count: 1` and `critical_path_length: 1`.
- **Scope duplication across sibling epics**: Two or more epics independently build the same data structure, UI surface, or API endpoint. Merge the overlapping epics into one, or re-split along an architectural sub-system boundary (e.g., backend vs. frontend) instead of the current axis. Deduplicate acceptance criteria and scope. Delete any epic files that were merged away and update the decomposition summary.
- **Multi-component/team epic**: Split into separate epics per the component/team tuple rule. Assign new epic IDs continuing the sequence (e.g., if last epic is E007, new ones are E008, E009).
- **Oversized epic**: Split by sub-deliverable into smaller epics.
- **Non-canonical component** (`INVALID`, `CONFLICT` or `BAD FLAG`): Run `python3 scripts/check_components.py {ID}` for the closest canonical names. Change only the epic's component fields (`component`, and `needs_component` where noted below) — e.g. `python3 scripts/frontmatter.py set <epic file> component="<canonical name>"` — to the canonical name that fits its scope (the owning or parent-level component). Only if no canonical component fits, keep the descriptive name and set `needs_component=true` instead, so the epic goes to human review rather than getting a misleading component. If the reviewer named a canonical component for a `needs_component: true` epic, set that component and `needs_component=false`.

### Type Correctness issues
- **Ungated Investigation dependency** (an epic lists an Investigation in `dependencies` without `gated_by`): the correct fix is to **set `gated_by` on the dependent epic** (to one of the Investigations it depends on, plus `gate_failure_impact`). Do NOT merge Investigation epics together, do NOT remove the Investigation from `dependencies`, and do NOT retype an Investigation as Implementation — `gated_by` is single-valued by design, so an epic blocked by two Investigations (e.g. Rule 19's fail-mode + security Investigations both gating the main Implementation) legitimately keeps both edges with one `gated_by`.
- **Rule-mandated Investigations are untouchable**: never merge, delete, or retype the Rule 19 fail-mode Investigation and security Investigation (safety-critical strategies) or the Rule 22 validation Investigation. If a review issue seems to require changing them, resolve it by adjusting `gated_by`/`gate_failure_impact` metadata instead.
- **Investigation should be Implementation**: Change the `type` field to Implementation — only for Investigations NOT mandated by a generation rule. Remove downstream blocking edges if the epic doesn't actually determine downstream structure. Add concrete artifact description.
- **Implementation should be Investigation**: Change the `type` field to Investigation. Add downstream blocking edges to epics whose scope depends on this epic's outcome.

### AI Implementability Scoring issues
- **Signal value incorrect**: Re-evaluate the specific signal(s) the reviewer identified as wrong. Update the values in the epic's type-appropriate frontmatter field — `ai_signals` for Implementation epics, `investigation_signals` for Investigation epics — and the corresponding rationale in `artifacts/epic-tasks/{ID}-ENNN-ai-signals.md`. Do **not** update `ai_implementability` or `ai_implementability_score` — the pipeline recomputes those automatically from the signal values.

### Acceptance Criteria issues
- **Missing rule-mandated AC**: Add the required AC to the epic:
  - Replacement epic → rollback/feature-flag AC
  - `docs-authoring` epic → "technically reviewed against implementation" AC
  - Epic with `konflux-onboarding` in dependency chain → "build pipeline green" AC
- **Vague/untestable AC**: Rewrite to be specific and measurable, derived from the strategy's acceptance criteria.

### Completeness issues
- **Missing strategy scope**: Create new epic(s) to cover the gap, following **Creating a new epic file** above (body first, then `frontmatter.py set` with the same frontmatter schema as existing epics). Assign new epic IDs continuing the sequence.

### Repository issues (repository mode only)

Apply only when the variables above this prompt include
`REPOSITORY_MODE=true`.

- Never edit a result file under `artifacts/repo-resolution/`, never
  invent a repository key, and never pick a repository yourself.
- **Wrong or missing `repository_key`:** set it to a key from the epic's
  verified result (`repository_resolution`), or to `null` when that result
  is unresolved.
- **Epic spans two repositories:** split it into one epic per repository,
  with a `dependencies` edge between them, each pointing at a result that
  contains its repository.
- **Work that needs a repository outside every verified result:** resolve
  that epic on its own, following the "Repository mode" item 4 of
  `skills/epic-decompose/prompts/decompose-agent.md` (request, skill,
  verify), then set its fields from the new result.
- Update the summary's **Repository Map** to match.
- Before finishing, run
  `python3 scripts/repository_resolution.py check-epics {ID}` and fix
  every problem it reports.

**When rewriting or adding epic body content:** Do not reference sibling epics by draft ID (e.g., "E001", "E003"). Describe dependencies in plain terms (e.g., "the OTEL env var injection capability" not "E003"). Draft IDs are internal to the decomposition and meaningless in Jira.

## Step 3: Update Decomposition Summary

If no corrections were needed (review passed with no issues), skip the updates below — nothing changed — and go to Step 4.

If corrections were applied:

1. Update the **Epic List** table to reflect any added, removed, or modified epics
2. Update the **Dependency DAG** diagram
3. Update the **HLR Traceability Matrix** if HLR mappings changed
4. If you set `needs_component=true` on any epic, add a one-line justification for it to the summary (epic ID, the descriptive component name, and why no canonical component — not even a parent-level one — fits)
5. Note the new `epic_count` and `critical_path_length` values. Do **not** write the summary's frontmatter yet — setting any summary field re-inserts the schema default `revised: false`, which the pipeline reads as "revision complete". Step 5 writes the counts and `revised` together in a single final command.
6. Re-validate the decomposition (without `--set-complete` the script writes nothing, so it does not touch the summary frontmatter):

   ```bash
   python3 scripts/check_decomposition.py {ID}
   ```

   The script re-validates the epic frontmatter (the schema; each main-plan `epic_id` equals its file name, every epic's `parent_strat` is {ID}, and `dependencies` is a list of epic ids with no surrounding whitespace), the DAG (cycles, dangling dependencies, branch epics), Rule 19 investigation wiring, Rule 6 repo-onboarding edges, and Staff Engineer Input component exclusions. If it exits non-zero, fix every problem it lists and re-run until it passes; if a fix adds or removes epics or edges, redo items 1-3 for that change (the Dependency DAG must still match every epic's `dependencies`) and update the values you noted in item 5. One exception: if the decomposition summary records that the decomposer judged the strategy not safety-critical (Rule 19) or a Staff Engineer Input exclusion not to apply, and the review did not dispute that judgement, keep it — re-run with the same flag (`--rule19-confirmed` or `--sme-scope-confirmed`), and do not add Investigations or reassign components the reviewer did not ask for.

## Step 4: Verify Consistency

Before marking the revision complete, verify:
- All epic files have valid frontmatter with all required fields
- No circular dependencies in the DAG
- Every epic referenced in `dependencies` lists actually exists as a file
- Every `docs-authoring` epic still depends on every non-`docs-authoring` Implementation epic, including any you added or split out, and each of those edges is in the Dependency DAG diagram (decompose.md Step 8c, docs-authoring self-check)
- The `epic_count` you noted in Step 3 item 5 (the pending value — not the one currently persisted in the summary frontmatter, which is stale until Step 5) matches the actual number of epic files. If no corrections were applied, compare the existing summary `epic_count` instead.
- `python3 scripts/check_components.py {ID}` exits 0 (fix every `INVALID`, `CONFLICT` and `BAD FLAG` line and re-run; `FLAGGED` lines are informational)

## Step 5: Mark Completion

As your **final action** — only after Step 4 passes — run the single `frontmatter.py set` on the decomposition summary, writing the final `epic_count` and `critical_path_length` (from Step 3 item 5; on the no-change path they are unchanged, so rewriting them is a no-op) together with `revised`:

```bash
python3 scripts/frontmatter.py set artifacts/epic-tasks/{ID}-decomposition.md epic_count=<N> critical_path_length=<N> revised=<true|false>
```

Pass your current `epic_count` and `critical_path_length` here; they are provisional. Once `revised` is set, the pipeline recomputes both from the epic files (`scripts/compute_dag_metrics.py`) and overwrites them. Do not run that script yourself during revision: it rewrites the summary frontmatter and re-inserts `revised: false`, which the pipeline reads as revision complete.

Use `revised=true` if any file changed in Step 2 **or Step 4** (a revision that needed no Step 2 corrections but fixed an `INVALID` or other inconsistency during Step 4 must not be marked unchanged). Use `revised=false` only if no file changed at all.

Do not return a summary. Your work is complete when you have set `revised`. The pipeline uses this field to detect that the revision agent has finished.
