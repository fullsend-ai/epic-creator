# ADR 166 Implementation Plan — Descriptor-Driven Planning Workloads

- **ADR:** fullsend#9965 — `docs/ADRs/0166-descriptor-driven-planning-workloads.md` (`0bf7497bf`)
- **Issue:** AISDLC-61 — Epic Creator
- **Status:** Implemented — in review (drafted 2026-12-03, updated 2026-12-15)
- **PR:** fullsend-ai/epic-creator#84 — `jira/AISDLC-61-pluggable-workloads`, rebased onto `main@ea3b9a6`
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
2. **Two descriptors** — `rhai-initiative` (new) + `rhaistrat-strategy` (today's production values). They differ only in `id` + `source`. (Selection is by `--workload` or the ticket's `(project, issue_type)` — see the deviations section; omission no longer means the legacy flow.)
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
- Entry: `--workload ID`, or selection path 3 — with no flag, the first
  fetched ticket's `(project, issue_type)` selects the descriptor that
  declares the pair (a Feature selects `rhaistrat-strategy` through its
  descriptor; an unclaimed pair refuses loudly). Omission no longer
  means the unbound legacy flow; only a run with no workload evidence
  in state runs legacy.
- State: workload id/version/descriptor digest + policy digests + source revision; boundary re-checks.
- Cross-stage handoff + selection/binding wired as above.

### 6. Verification
- Existing suite green; new negative tests (duplicate binding, missing attachment w/ fallback off, wrong issue type → reject before Jira write).
- Fixture parity: RFE Creator `types/epic/type.yaml` + Strategy Creator `epic-decomposer-contract.yaml` gain Initiative rows.

### Freshness check granularity (deliberate)

**Superseded draft model (2026-12-03):** the original design compared
Jira's issue-level `updated` timestamp against the one recorded at
fetch, refusing submission on any touch — including a comment. It was
replaced during implementation: it depended on a field nothing else
consumed and refused runs the content did not justify.

**Implemented model — content fingerprint:** fetch records a
`source_fingerprint`: a digest of exactly what the run consumed
(title, status, priority, components, links, the mode-resolved body,
and human-controlled labels — station-written labels excluded). The
submission-time live recheck recomputes the digest from the live issue
with the same body resolver and compares. A human edit refuses
submission with a re-fetch instruction; our own label writes do not
trip it; no timestamps. The fetch's repository-mode flag is recorded
alongside (`source_repository_mode`) so a fetch/submit flag mismatch
is named as such instead of misread as a content change.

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

- **Plan provenance (still owed to the ADR's live-recheck companion
  guarantee):** a re-fetch rebinds the source, but same-workload
  leftovers downstream (decompose/review) can complete from an
  earlier plan. The live recheck catches Jira-side drift only for
  explicit-ID runs; after a re-fetch it passes by construction (it
  compares against the newly fetched source), so it does NOT bound
  this case — the old plan's epics can be published against the new
  source. (Correction of the round-2 framing, per jctanner round 3.)
  Tracked follow-up (jctanner round-2 #1): stamp the source digest into
  decompose/review outputs or purge them on re-fetch.
- The derivable-defaults principle ("optional with defaults — for
  example, `id_pattern` derives from `project`") is satisfied on day
  one: the loader fills absent keys from `workloads/_defaults.yaml`
  before validation. Per-workload discovery is decided but deferred
  (per the ADR: "today the caller still supplies the query, and
  moving it into the descriptor is follow-up work").

## Deviations from the ADR

- **Selection by omission.** ADR 0166 ("By omission: the run binds
  `rhaistrat-strategy`") says an unflagged run binds the Feature
  workload. Implemented behavior (selection path 3): with no flag, the
  first fetched ticket's `(project, issue_type)` selects the descriptor
  declaring that pair — a Feature selects `rhaistrat-strategy`, an
  Initiative selects `rhai-initiative`, an unclaimed pair refuses
  loudly. The implemented behavior is the sensible one (the review
  endorsed it); an ADR annotation is proposed to record it.
