---
name: rhai-group
description: The rhai configuration group — where its sources live and how to read them. Read by the repository resolver and the decomposer (fullsend ADR 0184).
version: 1
group: rhai
sources:
  - id: architecture
    url: https://github.com/opendatahub-io/architecture-context
    ref: main
    release:
      directory: architecture
      prefix: rhoai-
    paths:
      - architecture/{release}/
      - overlays/
    role: architecture
  - id: mapping
    url: self
    ref: HEAD
    paths:
      - config/rhai/component-repositories.yaml
    role: mapping
  - id: universe
    url: self
    ref: HEAD
    paths:
      - config/rhai/repositories.yaml
    role: inventory
jira:
  repository_url_field: customfield_10933
---

# The rhai configuration group

One group, two sources. Everything a run needs to know about them is in
this file: where they live is the frontmatter above, how to read them is
below. Both the resolver and the decomposer read this skill.

## The architecture source

The corpus is `opendatahub-io/architecture-context`. Its `architecture/`
directory holds one directory per release, and the loader selects one at
the resolved commit by the rule the upstream README documents and the
other stations implement: the newest `rhoai-X.Y` directory, version
components compared numerically, a bare `rhoai-X.Y` (GA) above its own
`-ea.N` siblings, suffix numbers compared numerically. Set `version` on
the `release` block to pin one release instead (backtests, incident
reproduction); it must be a directory at the resolved commit.

Inside a release:

- `INDEX.md` — the full-system overview. Read it when a strategy touches
  three or more components.
- `PLATFORM.md` — platform-level capabilities and constraints.
- one `<component>.md` per component, with a `**Short**` line stating its
  purpose. The one-line purposes are the component list.
- `component-map.json` — the structured per-component data: each
  component's repository, its namespace, and its fork lineage. The
  resolver does not read it mechanically; use it as reference for where
  a component's code lives.
- `overlays/` — dated corrections to the generated per-release docs.
  An overlay amends what the release directory says; when the two
  disagree, the overlay is the newer truth.

**Which repository we mean (reading rule):** a component may have a
fork lineage — upstream origin, community fork, product fork. The
repository we mean is the **community fork** (`opendatahub-io`), and
that is what the resolver returns; the product fork is where code
lands by sync, not the repository an epic targets. This rule is the
group's own convention — it is not checked by any code, it is applied
by reading. The declared universe (`config/rhai/repositories.yaml`)
lists the community-level repositories and is the boundary a resolved
repository must be in.

**What "in platform" means here:** a component is in the platform if an
architecture context file exists for it in the selected release — the
one-line purpose list is the component inventory. A component not in the
selected release is new work, not missing documentation.

**Fork lineage:** `component-map.json` records each component's lineage
as full `org/name` strings, origin first. The published repository is
the lineage entry from `opendatahub-io` when one exists — the
contribution repository — otherwise the lineage origin. Never the
product fork that receives code by automated sync.

## The mapping source

`config/rhai/component-repositories.yaml` in this repository maps a Jira
component to candidate repository keys. Hints only: the resolver's
second phase confirms or overrides every entry against the architecture
source, because both the component on the ticket and the mapping itself
are human-maintained and can be wrong or stale.

## The tracker

Epics are submitted to the RHAI project. The resolved repository URL is
written to `customfield_10933`, a URL-type field; Jira matches URL
fields on exact value, so the canonical lowercase form the resolver
writes is what polling agents must query.
