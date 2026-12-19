# Epic Creator

Skills for decomposing refined RHAISTRAT strategies into implementation epic DAGs.

## Artifact Conventions

All skills read from and write to the `artifacts/` directory in the working directory.

```
artifacts/
  strat-tasks/                # Fetched strategy files (input)
    RHAISTRAT-1234.md          # Strategy with YAML frontmatter

  epic-tasks/                 # Decomposition output (per-epic files)
    RHAISTRAT-1234-E001.md     # Per-epic files with frontmatter
    RHAISTRAT-1234-E002.md
    RHAISTRAT-1234-decomposition.md  # Summary: DAG, traceability, ambiguity flags

  epic-reviews/               # Adversarial review of decomposition
    RHAISTRAT-1234-decomp-review.md

  repo-resolution/            # Repository resolution (ADR-0176, repository mode only)
    RHAISTRAT-1234-request.json     # Resolver input: description + components
    RHAISTRAT-1234-result.json      # Verified result: repositories + evidence, or unresolved
    RHAISTRAT-1234-verified.json    # Verification record (per-strategy)
    RHAISTRAT-1234-result.invalid.json  # Result moved aside after failed verification
    RHAISTRAT-1234-resolve-complete # Completion marker (resolver's final action)
    RHAISTRAT-1234-E001-request.json # Per-epic slice request (decompose-agent writes it)
    RHAISTRAT-1234-E001-result.json # Per-epic slice result (epic needs its own repo)

  decompose-runs/             # Pipeline run reports
    2026-05-04T12-00-00Z.yaml
```

### Repository mode (ADR-0176)

Off by default. `EPIC_CREATOR_REPOSITORY_MODE=true` enables it: `config/resolver.yaml`
(declares the architecture source, its release selection, and the component mapping in
`config/rhai/component-repositories.yaml`) is loaded once per run into
`tmp/repo-resolution/sources/`, and the pipeline runs a `RESOLVE_REPOSITORIES` phase
between FETCH and DECOMPOSE. Epic frontmatter gains `repository_key` and
`repository_resolution` (the result file that justifies the key). The flag accepts only
unset/empty/`true`/`false`; anything else is a hard error.

```bash
# Repository resolution helper CLI (scripts/repository_resolution.py)
python3 scripts/repository_resolution.py flag             # print on/off for the flag
python3 scripts/repository_resolution.py load             # validate config, snapshot sources
python3 scripts/repository_resolution.py ensure-loaded    # load sources or reuse a valid
                                                          #  snapshot (workspace bootstrap)
python3 scripts/repository_resolution.py prepare <ID>     # write the resolver request
python3 scripts/repository_resolution.py verify <ID> ...  # verify results (exit 1 = invalid
                                                          #  result, 2 = config/source failure)
python3 scripts/repository_resolution.py check-epics <ID> # validate epic repository assignments
```

`scripts/bootstrap.sh` is the single bootstrap entry point every launcher
calls. `scripts/fetch-architecture-context.sh` now runs under
`set -euo pipefail`: a failed clone, sparse-checkout, pull or symlink exits
non-zero instead of the previous exit 0, so a launcher that called it
directly sees failures it used to miss.

### Frontmatter

All task and review files use YAML frontmatter for structured metadata. Skills must use `scripts/frontmatter.py` to read schemas, set fields, and read validated data — never write YAML by hand.

```bash
# Get schema for a file type
python3 scripts/frontmatter.py schema strat-task
python3 scripts/frontmatter.py schema epic-task
python3 scripts/frontmatter.py schema decomp-summary
python3 scripts/frontmatter.py schema decomp-review

# Set/update frontmatter on a file
python3 scripts/frontmatter.py set <path> field=value field=value ...

# Read validated frontmatter as JSON
python3 scripts/frontmatter.py read <path>
```

### State Persistence

Long-running skills use `scripts/state.py` to persist state to `tmp/` files so it survives context compression. All skills must use this utility instead of inline bash commands (cat, echo, mkdir) to avoid unnecessary auth prompts.

```bash
python3 scripts/state.py init <file> key=value ...    # Create config file
python3 scripts/state.py set <file> key=value ...     # Update keys in place
python3 scripts/state.py set-default <file> key=value ...  # Set only if key absent
python3 scripts/state.py read <file>                  # Print file contents
python3 scripts/state.py write-ids <file> ID ...      # Write ID list (one per line, deduped)
python3 scripts/state.py read-ids <file>              # Print IDs space-separated
python3 scripts/state.py timestamp                    # Print current UTC time (ISO 8601)
```

## Jira Integration

### Read Operations (fetch strategies)

Read operations use the Jira REST API via `scripts/fetch_strategy.py`.

### Write Operations (create epics, link dependencies, apply labels)

Write operations use `scripts/submit.py`, run separately on the host after a
decomposition (the skill itself never writes to Jira). It creates nothing for a
strategy whose `artifacts/epic-reviews/{ID}-decomp-review.md` lacks `pass: true`
(`_check_review_passed`), so `--all` submits only strategies with a passing
review. For a strategy whose review passed, it:
- Creates one Epic in the `RHAI` project per epic file of the strategy
  (`artifacts/epic-tasks/{ID}-E*.md`) and writes the new key back to that
  file's `jira_key` (a re-run skips epics that already have one). Conditional
  branch files (`{ID}-BRANCH-*`) are not created as Epics: each branch is
  attached as a plan to its gating Investigation epic
- Adds `Blocks` links for the DAG's dependencies
- Labels the source RHAISTRAT `epic-creator-auto-decomposed`, only when all
  of its epics that passed `epic-task` validation were created AND no
  dependency-link or attachment phase failed (E3: a premature label is a
  permanent silent skip of a partial publish under processed-label skip
  policy); a file that fails validation is skipped with a warning and does
  not block the label

`scripts/cleanup_epics.py` undoes a submission so the strategy can be
decomposed again: it closes the auto-created epics as Obsolete, unlinks them
from the strategy and removes the strategy label. It does not delete the epics
or their `Blocks` links, and the `jira_key` values stay in the local epic files,
so a re-submit from the same artifacts skips those epics, re-applies the
strategy label and re-runs the link and attachment phases on them; re-decompose
to fresh artifacts before re-submitting.

In repository mode, `scripts/submit.py` additionally writes, per epic — only when
`EPIC_CREATOR_REPOSITORY_MODE=true` is set in the submit process's own environment;
with the flag unset, submit skips repository publishing and prints a loud warning
when the epics carry repository assignments:
- the canonical repository URL to the configured URL field (`jira.repository_url_field`
  in `config/resolver.yaml`, currently `customfield_10933`) — resolved epics only
- a `*-repository-evidence.md` attachment with the cited, pinned evidence
- a warning comment on unresolved epics (no repository could be assigned with evidence)

All repository checks run before any Jira write.

Required environment variables:

```
JIRA_SERVER=https://your-site.atlassian.net
JIRA_USER=your-email@example.com
JIRA_TOKEN=your-api-token
```

## Operator Reporting (skip accounting)

A systemic outage — every strategy attachment failing to download, say — does
not fail the run: per-ticket content failures skip that ONE ticket
(`SourceContentError`), the run stays green, and the exit code says nothing
about the skips. The skip accounting is data, not a nonzero exit
(AISDLC-991 WI-23):

- `tmp/fetch-skips.yaml` records the counts (`processed_label`,
  `existing_epics`, `uncheckable_epics`, `missing_attachment`,
  `download_failed`); it is rewritten at fetch completion and cleared at
  `init`, so it always reflects the current run. Download failures are
  their own category (`AttachmentDownloadError`): a transport failure is
  not a missing attachment, and the report says which it was.
- The run report (`artifacts/decompose-runs/<start>.yaml`) carries a
  `skipped` block built from that file, alongside `workload_id` — both the
  REPORT-phase generator and the post-script publisher include it. **An
  all-skipped batch publishes as `total: 0` with skip counts — watch the
  report, not the exit code.**
- The stderr aggregate covers the selection loop's categories and the
  write loop's download failures (`Skipped N strategies with attachment
  download failures`); other write-loop skips (empty attachments) appear
  only as per-ticket `Skipped <KEY>: …` lines. The yaml file is
  authoritative.

## Jira Field Mappings

Accepted source issue types are per workload (ADR 0166): see the
descriptors in `workloads/` — today `rhaistrat-strategy` (RHAISTRAT
`Feature`) and `rhai-initiative` (RHAISTRAT `Initiative`).

- **Projects read**: `RHAISTRAT` (per workload `source.project`)
- **Project written**: `RHAI` Epics (per workload `submission.*`)
- **Labels applied by this pipeline**: the workload's
  `source.processed_label` (`epic-creator-auto-decomposed` by default)
  on processed strategies, and `submission.labels.*`
  (`epic-creator-*`) on generated epics

## Workload Descriptors (ADR 0166)

The pipeline's workload rules are data, not code. A run selects one
workload at entry, one of two ways (ADR 0166): explicitly —
`python3 scripts/pipeline_state.py init --workload <ID>`; from the
ticket — with no flag, the first fetched issue's `(project, issue_type)`
selects the descriptor that declares that pair (a Feature selects
`rhaistrat-strategy`, today's flow now through its descriptor; an
unclaimed pair refuses loudly. Every stage resolves from the
selection: intake door checks (`id_pattern`, project,
issue type, approval labels, `source.content` — the content mode:
combined / description / attachment / attachment-else-description), planning
policies (`POLICY_FILE` bound from `planning.<stage>` into the agent
vars), the review gate (the scoring policy's `pass_score`), and submission
(destination, labels, link type, processed label).

The registry is the `workloads/` folder, loaded whole and validated
against `workloads/_schema/workload.schema.json` (duplicate IDs and
duplicate `(project, issue_type)` bindings are rejected). Station
conventions — the `Epic` issue type, `Blocks` links, the
`epic-creator-*` label vocabulary, the processed marker, and the
upstream approval labels — default from `workloads/_defaults.yaml`
(template values; `{name}` refers to the descriptor's own field, so
`id_pattern` derives from `project`). What a workload genuinely
chooses stays explicit in its descriptor. The workload version,
descriptor digest, every policy digest, and the fetched sources are
bound into pipeline state and re-checked at each stage boundary: a
changed input refuses resume and submission (re-fetch and re-plan).
The digest covers the descriptor's merged data, not the schema — a
schema-only widening (new optional field, no default) does not re-bind
existing runs, but ADDING a default in `_defaults.yaml` changes every
workload that lacked the field and re-binds them (deliberately; plan it
like any default edit). See `workloads/README.md` for the
schema-widening rules.
Resolution is fail-closed — a workload that is requested but cannot
be loaded stops the run rather than silently running unchecked.

## Pipeline Execution Constraint

When `tmp/pipeline-state.yaml` exists and the phase is not DONE:

1. A text-only response (no tool call) during pipeline execution terminates the CI process.
2. After launching each wave of agents, your next Bash call MUST be
   `python3 scripts/pipeline_state.py wait-for-wave`. This is a blocking
   synchronization barrier that reads artifact files on disk. On exit 3,
   re-run the same command.
3. Do not wait for agent-completion notifications — the wait-for-wave command
   is unrelated to the Agent tool's notification system.

## Eval Dataset Anonymization

Files under `eval/cases/` and `eval/shared/` must contain no PII — the same
policy as rfe-creator and strat-creator. Never commit real customer/partner
names, individual names, email addresses, internal Slack / Google Docs / Miro /
workshop links, or other personally identifiable or confidential information.

The dataset has two tiers: **synthetic** (`case-001..020`, `RHAISTRAT-90xx`,
authored from scratch) and **real** (`case-021..030`, `RHAISTRAT-80xx`, verbatim
anonymized snapshots of signed-off production strategies). Every case declares
its tier in `annotations.yaml`.

### Real-tier pipeline

Raw content never enters a committed file, and the fidelity path never passes
through a model — the body is the verbatim Jira description with substitutions
applied by script:

```bash
# 1. snapshot verbatim from an auto-saved Atlassian MCP result (git-ignored)
python3 eval/scripts/extract_strategy.py <mcp-tool-result.json>
# 2. per strategy, an LLM pass writes eval/.raw/<KEY>.tokens.yaml (semantic PII)
#    and <KEY>.meta.yaml (case slug, arch files, grader notes, and
#    sme_substantive, required for every strategy: true when the SME
#    section is substantive, otherwise false)
# 3. resolve originals -> fictional values globally in eval/.entity-map.yaml,
#    then build the cases (re-keys tickets, redacts links, provisions .context)
python3 eval/scripts/build_real_cases.py
# 4. gate: emails, non-public URLs, real-range ticket keys, entity-map originals
python3 eval/scripts/scan_real_pii.py
```

`eval/.raw/` and `eval/.entity-map.yaml` are git-ignored and are the only copies
of the originals the pipeline keeps. The MCP result file that step 1 reads is
another copy of the raw description: delete it once it has been extracted.
The builder writes the judge-gating annotations itself
(`valid_components` from `eval/shared/real/rhai-components.txt`,
`sme_substantive` from the meta file), so a rebuild reproduces the committed
cases byte for byte. A missing or non-boolean `sme_substantive` or an empty
component list aborts the build before any case file is written, also under
`--check-only`; `tests/test_eval_dataset.py` pins both the dataset and the
builder. A strategy's own key becomes its case's `synthetic_key` (the
`RHAISTRAT-80xx` above); every other ticket key it references is re-keyed into
7000-7899. `scan_real_pii.py` flags any
Jira-prefixed key outside 7000-9999, so high-numbered real keys cannot slip
through. Two lessons already paid for: keep public vendor names (a cloud
provider whose name is also a CRD kind was wrongly anonymized, contradicting the
vendored public architecture docs), and never re-key technical identifiers that
merely look like Jira keys (`KEM-768`, `AC-2`, `SHA-256`).

The rules below govern any future case, especially ones derived from real
strategies:

- **Replacements you invent — web-search every one** (bare-name query only) to
  catch collisions with real companies; prefer clearly invented compounds.
  rfe-creator shipped six "fictional" names that turned out to be real
  companies and had to redo them.
- **Originals from real data — keep them out of search engines.** Never search
  emails, usernames, internal links, or any name combined with context.
  Individuals are replaced unconditionally — there is nothing to verify.
- **Keep names consistent across files** (same real entity → same fictional
  entity), including input.yaml, the strat-task file, and annotations.yaml.
- **Kept as-is (not PII):** Red Hat and its products, upstream/OSS projects,
  public vendors and hardware, generic team names, RHAISTRAT ticket keys
  (use the synthetic 9xxx range for invented ones), public GitHub/docs URLs.
- `eval/runs/` is git-ignored: run artifacts contain local machine paths and
  raw model transcripts and must not be committed or shared unscrubbed.

## Architecture Context

The pipeline fetches architecture context from [opendatahub-io/architecture-context](https://github.com/opendatahub-io/architecture-context) into `.context/architecture-context/` at bootstrap. In repository mode, no second fetch happens: `.context/architecture-context` is a symlink to the resolver's already-loaded snapshot (`tmp/repo-resolution/sources/architecture`), so decomposition and resolution read the same commit. The loader selects the release at that commit (the newest `rhoai-X.Y` directory: versions compared numerically, a bare `rhoai-X.Y` above its own `-ea.N` siblings, suffix numbers compared numerically), unless `config/resolver.yaml` pins `release.version`; the manifest records `release.selected` and `selected_by`, the load prints them, a selected release without `component-map.json` fails the load, and mapping keys missing from its component map are reported at load and dropped from Phase 1 hints. With the flag off, it clones the repo and auto-detects the newest `rhoai-*` folder — main's behavior. A component is "in the platform" if it has an architecture context file.

Architecture context is used during decomposition to:
- Validate component existence and dependencies
- Determine upstream dependency maturity
- Inform AI implementability scoring (Signal 9: architecture claims)
