# ADR 166 Implementation Plan — Descriptor-Driven Planning Workloads

- **ADR:** fullsend#9965 — `docs/ADRs/0166-descriptor-driven-planning-workloads.md` (`0bf7497bf`)
- **Issue:** AISDLC-61 — Epic Creator
- **Status:** Draft 2026-12-03
- **PR:** fullsend-ai/epic-creator#84 — `jira/AISDLC-61-pluggable-workloads` from `main@1ae6c8b`
- **Handoff:** `HANDOFF.md` in this ticket folder

## Goal

Make Epic Creator's workload rules **data, not code**: one descriptor per workload, validated at startup, chosen once at entry. RHAI Initiatives are the immediate benefit (today only Features work); any future Jira project / issue type becomes one more descriptor, not a pipeline change. Feature path stays identical — flow guarantee, proven by tests.

## Non-goals

- No change to discovery being caller-supplied (Discovery is *decided* to move per-workload, not built here).
- No `fullsend/config.yaml` wiring (AISDLC-53, separate).
- No repository-mapping logic — AISDLC-90 / ADR 0176 travels independently.

## Shared vocabulary (post-review fix)

Keys where the concept already exists in `rfe-creator` / `strat-creator`
(`types/<name>/type.yaml`, `types/_schema/type.schema.json`) keep their
Epic-Creator names; the schema's field descriptions record the shared
counterpart informatively, so the two stations can be reconciled by
renaming later without a behavioral change:

- `source.{project, issue_type, id_pattern}` ~ `inputs[].jira.{project, issue_type, key_prefixes}`
- `handoff_type` ~ `from_type`
- `ready_labels` ~ `gate.labels_all`
- `attachment_template` / `source.content` (content mode; was `description_fallback` in early drafts) ~ `body_source.{attachment, fallback}`
- `skip_policy: processed-label` + `processed_label` ~ `skip_if.labels_any` / `label_on_input`
- `submission.parent` + `dependency_link_type` ~ `relation.dependency_link_type`; strat-creator's `produces[]` carries `{kind: parent, dependency_link_type: Blocks}` for exactly these sibling links
- `submission.labels.*` ~ `conventions.labels.*`
- `planning.{decompose,review,revise,artifact_template}` ~ `pipeline.prompts.*` in the shared schema
- `planning.scoring` ~ `pipeline.rubric` plus `schema.review.verdict_rules` (rfe-creator's typed judgement files, strat-creator's rubric block)
- `skip_policy: child-epics` ~ the remote-children processed gate rfe-creator's paper fixture of this pipeline records (`snapshot.processed_gate: remote_children`)

Genuinely Epic-Creator-specific: the canonical-components vocabulary and the per-document digest binding. Whether the registry later converges on the shared shape is a separate decision; this table starts from the accurate mapping.

## Deliverables

1. **Registry** — `workloads/` folder on disk, loaded whole at run start. Rejects missing fields, duplicate IDs, duplicate `(project, issue_type)` bindings.
2. **Two descriptors** — `rhai-initiative` (new) + `rhaistrat-strategy` (today's production values; omitting `--workload` is what is behavior-identical to main — explicitly selecting it additionally enables the door checks). They differ only in `id` + `source`.
3. **Policies** — `workloads/policies/rhai/v1/{decompose,review,revise,artifacts}.md` + `scoring.yaml` (code-enforced thresholds). Prompts become shells that read `POLICY_FILE`.
4. **Stage wiring** — every stage resolves behavior from the selected descriptor; digests bound into state; changed descriptor/policy/source rejects resume.
5. **Handoff record** — `source` = record from Strategy Creator (fixture-tested, copied vocab, `inputs:` stays lint-only upstream).
6. **Discovery** — no code change now; doc the decision that each workload will own its query. Named Initiative-production follow-ups (all outside this PR; AISDLC-61 excludes changes to the other two stations): the scheduled job's Initiative query with a `--workload rhai-initiative` run (plus the decision whether Initiatives carry a Target Version at all); strat-creator's contract fixture gaining the Initiative row; rfe-creator's paper epic fixture gaining the `initiative-strategy` input. Until those exist, the production path picks up Features only.

## Milestones

### 1. Scaffold (done in #84)
- [x] `workloads/README.md`

### 2. Registry + validation
- JSON Schema `workloads/_schema/workload.schema.json` (shared-key names + Epic-Creator-only keys).
- Loader in `scripts/workload.py` or new `scripts/descriptor.py`: `load_registry(workloads_dir)` → validated dict.

### 3. Descriptors
- `workloads/rhai-initiative.yaml` (attachment-only, `processed-label`, initiative handoff).
- `workloads/rhaistrat-strategy.yaml` (mirror today's main — derivable defaults become optional later).

### 4. Policy extraction
- Split `skills/epic-decompose/prompts/*.md` → `workloads/policies/rhai/v1/*.md` + thin `POLICY_FILE` shell.
- Wire `scoring.yaml` thresholds into code that previously held literals.

### 5. Stage integration
- Entry: `--workload ID` (omission = legacy single-workload — same flow, `rhaistrat-strategy` values).
- State: workload id/version/descriptor digest + policy digests + source revision; boundary re-checks.
- Cross-stage handoff + selection/binding wired as above.

### 6. Verification
- Existing suite green; new negative tests (duplicate binding, missing attachment w/ fallback off, wrong issue type → reject before Jira write).
- Fixture parity: RFE Creator `types/epic/type.yaml` + Strategy Creator `epic-decomposer-contract.yaml` gain Initiative rows.

### Freshness check granularity (deliberate)

The submission-time live recheck compares Jira's issue-level `updated`
timestamp against the one recorded at fetch. Any touch — including a
comment — refuses submission with a re-fetch instruction. That is the
chosen fail-closed direction: a content-hash comparison would need the
live ADF to convert to markdown byte-identically to the fetched file,
which is fragile; a false refusal costs one re-fetch, a missed drift
costs a wrong submission.

## Known residual

FETCH completion is file existence. The BATCH_START purge removes
strategy files fetched under a different workload (or legacy), so
cross-workload leftovers re-run the door checks. A file fetched under
the *same* workload in an earlier run is kept and completes FETCH
without re-contacting Jira: its content is digest-bound, and the
submission-time live recheck now catches Jira-side drift (approval
labels, content freshness) before any write. What remains: explicit-ID
runs over such a leftover still re-decompose rather than skip (the
skip needs live data at FETCH); JQL-mode runs are unaffected. The
ADR-owed producer-contract CLI (`schema TYPE --workload ID`),
ARTIFACT_TEMPLATE dispatch injection, and the submission-time live
recheck are implemented.

## Open after this PR
- Nothing owed to the ADR beyond what the plan's milestones build.
  The derivable-defaults principle ("optional with defaults — for
  example, `id_pattern` derives from `project`") is satisfied on day
  one: the loader fills absent keys from `workloads/_defaults.yaml`
  before validation. Per-workload discovery is decided but deferred
  (per the ADR: "today the caller still supplies the query, and
  moving it into the descriptor is follow-up work").
