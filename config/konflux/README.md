# konflux configuration group

The `konflux` group's declaration (ADR-0176). The RHAI group's configuration
at `config/resolver.yaml` is unaffected by anything here.

**This directory holds the declaration only.** The group's facts live where
their owners maintain them — [`konflux-ci/agent-plugins`](https://github.com/konflux-ci/agent-plugins),
`skills/red-hat-konflux-teams/` — and the loader fetches, snapshots and
hashes them per run. Nothing is copied into this repository, so nothing here
can drift from upstream.

## Declared sources

| Role | Path in the source | Purpose |
|---|---|---|
| `architecture` | `skills/red-hat-konflux-teams/`, `skills/konflux-architecture/` | evidence Phase 2 cites, and each skill's `SKILL.md` as the source's own reading guidance |
| `mapping` | `references/component-repositories.yaml` | KONFLUX Jira component → repository keys (Phase 1 hints) |
| `inventory` | `references/repositories.yaml` | the approved repository keys |
| `repository_data` | `references/component-map.json` | repository key → namespace and name |

The workload descriptor's submission routing reads
`references/repository-projects.yaml` from the same pinned sources.

## The generated reference files

`references/component-map.json`, `repositories.yaml`,
`component-repositories.yaml` and `repository-projects.yaml` are **views of
the upstream ownership data**, generated beside the reference files that
skill already publishes:

```bash
python3 -I scripts/gen_konflux_group.py <agent-plugins-checkout>
```

They are derived from `data/repo-owners.yaml` (`org/repo` → owning team, with
a one-line clarification) and `data/teams/*.yaml` (team → `jira_project`,
`jira_components`). Keeping them upstream means the team that owns the facts
owns the views, and epic-creator only declares paths.

Scope: `konflux-ci` only. `repo-owners.yaml` also covers `conforma` and
`hermetoproject`; including them collides on bare repository keys
(`conforma/e2e-tests` against `konflux-ci/e2e-tests`). Dot-prefixed meta
repositories are excluded — the mapping schema's key pattern rejects them.

## Why there is no architecture-context corpus

ADR-0176: *"Any configuration group points at its own architecture repository
— the resolution logic does not change."* Konflux maintains its architecture
knowledge as skills rather than as a generated corpus, so the `architecture`
source is `agent-plugins` itself.

Coverage note: `red-hat-konflux-teams` gives a one-line purpose for all 109
repositories, while `konflux-ci/architecture` documents 17 services in depth.
Breadth was preferred because a repository with no citable text can only
resolve to *unresolved*. Revisit after the backtest if evidence quality,
rather than coverage, turns out to be the limit.

## The workload descriptor is parked, not active

`workload.konflux-feature.yaml` sits here rather than in `workloads/`. A
descriptor in `workloads/` claims its `(project, issue_type)` as soon as the
registry loads, and the code that would consume this one does not exist yet:
`submit.py` reads `submission.project` once per strategy and sends it to Jira
as-is, the journal stores it, resume calls `.replace()` on it, and
`cleanup_epics.py` interpolates it into JQL. A ready-labelled KONFLUX Feature
would fail part-way through submission rather than loudly at intake.

The file's header lists what must exist before it moves: the per-epic project
lookup (ADR 0181 / #184), a per-workload component fetch, and group-aware
resolver loading. The workload schema is deliberately left alone for the same
reason — nothing advertises the `group` key or the object form of
`submission.project` until the lookup that reads them exists.

## Policies

The descriptor references `workloads/policies/rhai/v1/` for four of its five
policy documents. Only `decompose.md` diverges — it names the canonical
component list by path — so that one is forked to
`workloads/policies/konflux/v1/`. ADR 0166 allows this: a family "names a
policy set, not a group of workloads".

The fork carries two changes, both because `.context/architecture-context/`
is a fixed path whose contents are whichever group's corpus was fetched:

- it names this group's component list rather than RHAI's
- it detects a new component from `repo-owners.yaml` rather than from "a
  per-component document exists". This group's architecture context is one
  ownership file plus service docs for a subset of repositories, so under the
  rhai rule every real Konflux repository would look absent and the
  decomposer would fire the `repo-onboarding` / `konflux-onboarding` chain
  for all of them

Follow-up: let the policy name the component list through the descriptor's
`planning.components.file` instead of hardcoding a path. That removes the
first difference; the second is a genuine divergence in how the two groups'
sources are organised and will stay.

## Known gaps

- **No Jira URL field.** `jira.repository_url_field` is omitted rather than
  pointed at a wrong field: `customfield_10933` ("URL") is on RHAI's Epic
  screen and absent from KONFLUX's Epic and Feature create metadata.
- **`ready_labels` is a placeholder.** `konflux-epic-creator-ready` is not a
  label any KONFLUX Feature carries. The Konflux team has to adopt one.
- **18 of 40 KONFLUX components are mapped.** The rest belong to teams owning
  no `konflux-ci` repository, or record no `jira_components`. Unmapped
  components skip Phase 1 hints; Phase 2 still resolves.
- **Two stale entries upstream.** `teams/*.yaml` lists `Radas` and
  `konflux-notification-service` as `jira_components`; neither is a KONFLUX
  component.
- **No backtest yet.** ADR-0176 requires one before repository mode goes on
  in production.
