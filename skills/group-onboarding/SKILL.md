---
name: group-onboarding
description: Interview a group owner and generate everything needed to onboard a new configuration group (fullsend ADR 0184) — the group skill, the workload descriptor, and the policy family. Ask the questions below, write the artifacts, validate them.
---

# Group Onboarding

You are onboarding a new **configuration group**: a platform whose
documentation, repositories, and tracker projects epic-creator will work
with. A group is three things (fullsend ADR 0184):

1. a **group skill** — `skills/<group>/SKILL.md`: frontmatter declares
   where the group's knowledge lives (what code parses), body explains
   how to read it (what agents follow)
2. a **workload descriptor** — `workloads/<id>.yaml`: what tickets to
   fetch, and which group skill the run binds
3. a **policy family** — `workloads/policies/<group>/v1/`: the group's
   own decomposition rules. All five files, owned by the group,
   depending on no other group's files

The end state: **adding this group required no test edits** — the suite
is group-agnostic. If you find yourself editing tests to accommodate
the group, stop and report it: the design has regressed.

## How to run this skill

Interview the group owner in one sitting if possible. Ask the questions
below **in order**; each phase feeds specific keys of the artifacts.
Do not invent answers — where the owner is unsure, record the
uncertainty in the skill body as an explicit open question, or leave the
key out (most optional keys fail closed, which is correct). When an
answer contradicts a constraint below, say so and stop for that item.

## Phase 1 — identity

- **Group name** — kebab-case (`rhai-group`, `konflux-group`). One word
  for the platform.
- **Source tickets** — which Jira project, which issue type(s)? Does the
  ticket carry its plan as an attachment or in the description?
- **Multiple workloads?** — one descriptor per *kind* of input ticket
  (e.g. Initiatives and Features), all binding the same group skill.
- **"Ready to decompose"** — how does a ticket signal it may be
  decomposed? A label? Who agrees on it? If no marker exists yet, this
  must be settled with the ticket owners before production use — use a
  placeholder and say so.
- **Already-done tickets** — how do we recognize a ticket that was
  already decomposed (a processed label, or child epics)?
- **Identity** — which fields identify the same ticket across re-runs?
- **Component vocabulary** — which Jira project holds the canonical
  component list epics are filed against (`planning.components`)? Are
  the components the repositories themselves, or a vocabulary of their
  own that must be matched to repositories?

## Phase 2 — knowledge sources

These answers become the `sources:` list. A source is a repository +
ref + paths + a role (`architecture` for knowledge, `mapping` for
hints, `inventory` for the approved boundary). Any number of
architecture sources is allowed.

- **List the group's repositories** — the code repositories epics can
  target. Are the platform's *components* the repositories themselves,
  or a separate vocabulary (Jira components) mapped onto them? This
  decides how "component" is handled downstream.
- **Is there a repository that describes the repositories?** — an
  architecture or meta repo holding ownership, teams, one-line
  descriptions. There may be more than one: breadth (one line per repo)
  and depth (service docs, decision records) often live in different
  repos — declare each as its own source.
- **Does that repo expose skills?** — SKILL.md files carrying reading
  guidance. What does each hold? Note them in the skill body as the
  reading order.
- **How do you know a component is in the platform?** — the single most
  important question. For rhai: a documentation file exists for it. For
  a group with one ownership list: the repository appears on the list.
  The answer becomes the skill body's "in platform" rule — and it must
  NOT be a per-component document check unless the group really stores
  one document per component.
- **Does the knowledge have versions?** — release directories? How is
  the current one selected (newest by a naming rule)? Or no releases at
  all (omit the `release` block)?
- **What turns a repository key into a real repository?** — the
  component map: namespace, name, and if the group has forks, the
  lineage order. Which organization's entry is the one contributions go
  to (never an automated-sync product fork)? Where does the map live?
- **Jira component → repository hints** — is there (or should there be)
  a mapping file? Maintained by whom? Hints are suggestions only; the
  resolver must still prove each assignment with evidence. If none
  exists, omit the mapping source.
- **An approved repository boundary?** — a list every resolved
  repository must appear in, checked before any tracker write. Omit if
  the group prefers relying on evidence alone.
- **Where do the data files come from?** — the component map, the
  hints, and the inventory are usually *generated* from the group's own
  ownership data, not written by hand (konflux's were generated from
  repo-owners.yaml by a script). Ask: who generates them, from what,
  and where are they published? If they are not yet published where the
  declaration points, record that as an open blocker — do not hand-copy
  generated data into this repository as a workaround.
- **Does the group need consumer extensions?** — e.g. a tracker field
  section the shipped resolver schema knows nothing about. If yes, the
  group needs its own `skills/<group>/_schema/resolver.schema.json`:
  a copy of the shipped schema plus exactly the extension. The suite
  pins the copy to the shipped schema, so it cannot drift silently.
  If the group has no consumer extension (konflux has none), no
  `_schema/` directory at all.

  **Adding a new repository-field option (publication kind)** — when a
  group's tracker cannot take a URL-type field (konflux cannot), add a
  new kind in three steps:
  1. **Schema:** extend the group's `_schema/resolver.schema.json`
     override with a typed key under `jira:` — e.g.
     `repository_labels: {type: array, items: {type: string}}` — and
     keep `additionalProperties: false`; never loosen the shipped
     schema.
  2. **Code:** teach `publication()` in `scripts/repository_resolution.py`
     (consumed by `submit.py`) to read the key and write it. Labels use
     Jira's `update: {labels: [{add: ...}]}`; text fields use the same
     write call as the URL field. Record the field's JQL matching
     semantics in the group skill's body (URL fields and labels match
     exactly; text fields match partially — downstream polling agents
     must know which contract holds).
  3. **Tests:** publication tests for the new kind (same pattern as
     `TestJiraFieldId`), and keep the drift-pinning test green — the
     override must remain the shipped schema plus exactly the group's
     extension.
  Prefer labels when the goal is only a machine-queryable pointer:
  they exist in every project, need no Jira admin, and match exactly
  in JQL like URL fields do. Text fields need a Jira admin and change
  the matching contract — decide that with ADR 0181's submission work,
  not quietly.

## Phase 3 — reading rules

These answers become the skill body. The test for a good question here:
*what would a human decomposing one ticket today actually do?*

- **Walk me through a manual decomposition** — if a person had to turn
  one ticket into epics today: what do they read first, second, third?
  What documents exist, what is each for, when is each consulted?
- **What does missing documentation mean?** — new work to be created, or
  a gap to work around? (For rhai: a component not in the selected
  release is new work, not missing docs.)
- **What overrides what?** — dated corrections over generated docs? Any
  source-of-truth ordering the reader must know?
- **What justifies choosing a repository for a piece of work?** — what
  counts as evidence for this group?

## Phase 4 — tracker configuration

These answers become the descriptor's `submission:` block and the
skill's `jira:` frontmatter section (optional — omit it entirely if the
group has no suitable field).

- **Where do epics go?** — one project, or does each team keep its own?
  One project today is the only supported shape; per-team projects need
  ADR 0181's routing and its own decision — record the group's answer
  now, mark the descriptor's project as a placeholder if the real
  answer is "per-team".
- **Is there a URL-type field** on the epic for the repository URL? If
  none: the `jira:` section is omitted and repository mode cannot
  publish URLs — runs stop at submission with an explicit error until a
  decision is made (add a field, use a text field, or attachment-only).
- **Submission mechanics** — issue type, parent link, dependency link,
  labels: the registry defaults cover these; only record deviations.

## Phase 5 — decomposition rules

These answers become the policy family. Start by copying all five files
from an existing family (`workloads/policies/*/v1/`) into the new
group's directory, then adjust:

- **Group-specific epic types** — e.g. repository onboarding chains,
  license validation, pipeline onboarding. What work does this group
  require before regular implementation can proceed, and in what order?
- **New-component handling** — when a component is *not* in the
  platform, what epic chain is generated?
- **Triage** — what makes a ticket too small to decompose ("below
  threshold")? What makes it documentation-only?
- **Scoring** — the AI-implementability signals and pass thresholds:
  keep the defaults unless the group's work is materially different.

Keep reading knowledge out of the policy: anything about *where
knowledge lives or how to interpret it* belongs in the group skill's
body; the policy stays about *how to decompose*.

## Generation

Write the three artifacts. The group skill's frontmatter must validate
against the shipped schema (or the group's own `_schema/` override if
it needs consumer extensions):

```bash
python3 skills/repository-resolution/scripts/sources.py validate \
    --config skills/<group>/SKILL.md
python3 -c "from scripts.workload import load_registry; \
    print(load_registry()['<workload-id>']['group_skill'])"
```

Then verify the whole suite passes with **zero test edits**:

```bash
python -m pytest tests/ -q
```

The generic group-skill test picks the new skill up automatically once
a workload binds it. If the group's data files are not yet published
where the declaration points (upstream repos), loading will fail
loudly — that is correct; record the publication as an open blocker in
the skill body, and use the loader's `validate` (no fetching) to check
the declaration until then.
