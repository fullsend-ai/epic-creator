---
name: konflux-group
description: The konflux configuration group — where its sources live and how to read them. Read by the repository resolver and the decomposer (fullsend ADR 0184).
version: 1
group: konflux
sources:
  # Breadth: the Konflux team's own ownership and architecture skills.
  # Every repository in the group appears there with its owning team.
  - id: ownership
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/
      - skills/konflux-architecture/
    role: architecture
  # Depth: the service documentation and the decision records.
  - id: service-docs
    url: https://github.com/konflux-ci/architecture
    ref: main
    paths:
      - architecture/
      - ADR/
    role: architecture
  # The group's user-facing documentation.
  - id: docs
    url: https://github.com/konflux-ci/docs
    ref: main
    paths:
      - modules/
    role: architecture
  # Jira component -> repository keys (Phase 1 hints), generated upstream
  # from the same ownership data, beside the reference files that skill
  # already publishes, so the hints are maintained by the team that owns
  # the facts.
  - id: mapping
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/references/component-repositories.yaml
    role: mapping
  # The approved repository inventory: every resolved repository must
  # appear here, checked in code before any Jira write. The konflux-ci
  # organization is wide, so the group takes the boundary rather than
  # relying on the evidence requirement alone.
  - id: inventory
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/references/repositories.yaml
    role: inventory
# Repository keys are bare repository names; namespace and name come from
# each entry's single-element lineage. There are no release directories
# here, so no `release` block is declared and no {release} token is used.
repository_data:
  source: ownership
  path: skills/red-hat-konflux-teams/references/component-map.json
  host: github.com
  preferred_org: konflux-ci
---

# The konflux configuration group

One group, three knowledge repositories plus its mapping and inventory.
Everything a run needs to know about them is in this file: where they
live is the frontmatter above, how to read them is below. Both the
resolver and the decomposer read this skill.

## The ownership source

`konflux-ci/agent-plugins` carries the group's breadth, as two skills:

- `skills/red-hat-konflux-teams/` — for every repository in the group:
  the owning team and a one-line clarification of what it does.
  `data/repo-owners.yaml` is the ownership list; `references/` holds the
  component map, the approved repository inventory, and the
  component-to-repository hints.
- `skills/konflux-architecture/` — the Konflux team's reading guidance
  for their service documentation. Each source's own `SKILL.md` is that
  source's guidance; read it first when a strategy needs service depth.

**What "in platform" means here:** a component is in the platform if
its repository appears in the ownership data (`repo-owners.yaml`). Do
NOT judge this by whether a per-component document exists — this
group's architecture context is one ownership file plus service docs
for a subset of repositories, so most in-platform repositories have no
document of their own and absence of a document means nothing. A
repository not in the ownership data is new work, not missing
documentation.

## The service-docs source

`konflux-ci/architecture` carries the group's depth: `architecture/`
holds the service documentation for a subset of the group's
repositories, and `ADR/` holds the group's decision records. Use these
to understand a service's internals and prior decisions. They never
determine platform membership — the ownership data does.

## The docs source

`konflux-ci/docs` is the group's user-facing documentation site (Antora
modules: building, compliance, releasing, testing, and the rest). Use it
to understand behavior contracts visible to users. It is not an
inventory.

## Repository keys

Repository keys are bare repository names. The component map records
each repository's lineage as single-element `org/name` entries; the
published repository is the lineage entry from `konflux-ci` when one
exists, otherwise the lineage origin — for this group the two coincide:
its repositories live in the `konflux-ci` organization directly.

## The mapping source

`skills/red-hat-konflux-teams/references/component-repositories.yaml`
maps a Jira component to candidate repository keys. Hints only: the
resolver's second phase confirms or overrides every entry against the
ownership data, because both the component on the ticket and the
mapping itself are maintained by humans and can be wrong or stale.

## The tracker

KONFLUX has no URL-type field, so this group declares none: the
frontmatter carries no `jira` section. Until a publication decision is
made — adding a URL field, using a text field, or publishing only the
evidence attachment — a repository-mode run of this group cannot
publish repository URLs and stops at submission with an explicit error
rather than writing a wrong-shaped field.
