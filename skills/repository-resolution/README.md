# repository-resolution

A standalone skill: an issue's text in, the repositories its work touches out —
each backed by evidence cited verbatim from pinned architecture context — or
`unresolved` with a reason and candidates. It knows nothing about the consumer:
no Jira, no epics, no pipeline.

```
SKILL.md                        the agent's instructions
scripts/sources.py              load & validate a config, fetch & pin sources
scripts/lookup.py               deterministic lookups (hints, repo details)
scripts/verify.py               validate a result
schema/resolver.schema.json     the config contract (ships with the skill)
schema/result.schema.json      the result contract (what verify.py enforces)
```

## Using the skill — the consumer contract

**1. Write a config** declaring your sources and where repository details
come from. Validated against the schema shipped here — the schema mirrors
what the skill's code actually reads, which is why they live together. A
`_schema/resolver.schema.json` next to your config replaces the shipped
one, but only to make validation stricter for your group (for example,
restricting which organizations `preferred_org` may name): the schema
cannot add or change the skill's behavior, only reject configs earlier
and more precisely than the code would.

```yaml
version: 1
group: my-group
sources:
  - id: architecture
    url: https://github.com/my-org/my-architecture-context   # or `self`
    ref: main
    paths: [docs/]
    role: architecture
repository_data:
  source: architecture          # the declared source that holds the repository
                                # details (key -> namespace, name, lineage)
  path: docs/component-map.json # the file with those details, inside it
  host: github.com              # any git host; nested groups work
  preferred_org: my-org         # optional: when the repository data records a
                                # fork lineage, publish the lineage entry from
                                # this organization — the contribution level —
                                # or the lineage origin when it has none; never
                                # the product-fork level
```

### Release selection

A source that keeps one directory per release can let the loader choose the
release at the resolved commit instead of hardcoding it. Declare `release`
on the source and name the chosen directory with a whole `{release}` path
segment, in its `paths` and, when it is the data source, in
`repository_data.path`:

```yaml
sources:
  - id: architecture
    url: https://github.com/my-org/my-architecture-context
    ref: main
    release:
      directory: docs           # holds one subdirectory per release
      prefix: product-          # releases are named product-X.Y[.Z][-suffix]
      version: product-3.6      # optional: an explicit pin (wins)
    paths: ["docs/{release}/"]
    role: architecture
repository_data:
  source: architecture
  path: docs/{release}/component-map.json
```

The release is the explicit `version`, which must be a directory at the
commit (an unknown value is a configuration error, raised before the
manifest is written); else the newest `<prefix>X.Y[.Z][-suffix]` directory:
version components compare numerically (`product-3.10` after
`product-3.9`), a bare name outranks its own suffixed siblings
(`product-3.7` after `product-3.7-ea.1`, while `product-3.8-ea.1` is after
`product-3.7`), and the numbers in a suffix compare numerically (`-ea.10`
after `-ea.2`). Names that rank equal are ordered by name, so every host
selects the same directory. The manifest records the selection under the
source's `release` (`directory`, `selected`, `selected_by`: `version` or
`newest`) and the resolved paths, and `load` prints it. The selected
release must contain the `repository_data.path` file, and the load parses
it: a file that cannot be read or has no `components` fails the load. A
failed load removes its output directory.

### Source roles

A config declares up to three roles (`role` on each source):

- **architecture** — at least one. The evidence base: quotes cited in results
  must exist verbatim in an architecture source's pinned snapshot, inside its
  declared paths; a group whose documentation spans several repositories
  declares each. Also a common home for `repository_data` (as above).
- **mapping** — optional, at most one. Turns tracker components into
  repository keys for the Phase 1 hint lookup. One file, a YAML map:

  ```yaml
  components:
    AI Core Dashboard: [odh-dashboard]
    Model Serving: [kserve, odh-dashboard]
  ```

  With no mapping source, Phase 1 is skipped (`{"skipped": "no-mapping"}`)
  and every assignment rests on architecture evidence alone. A key the
  repository data does not contain (it left a newer release, say) is
  dropped from the hints: the load reports it in the manifest
  (`dropped_hint_keys`, `warnings`) and the run continues.
- **inventory** — optional, at most one. The group's approved repositories:
  one file with a `repositories` list of keys. When declared, verification
  rejects a result naming a repository outside it.

A consumer may declare settings of its own beyond these roles — the skill
ignores anything it does not know; a consumer-side schema override
(`_schema/resolver.schema.json` next to the config) is where such sections
are validated.

**Adding a new repository-field option (publication kind)** — for a
consumer whose tracker cannot take a URL-type field (KONFLUX cannot),
maintainers extend the publication contract in three steps:
1. **Schema:** add a typed key under `jira:` in the group's
   `_schema/resolver.schema.json` override — e.g.
   `repository_labels: {type: array, items: {type: string}}` — keeping
   `additionalProperties: false`; never loosen the shipped schema.
2. **Code:** teach the consumer's publication builder (epic-creator:
   `publication()` in `scripts/repository_resolution.py`, consumed by
   `submit.py`) to read the key and write it. Labels use Jira's
   `update: {labels: [{add: ...}]}`; text fields use the same write
   call as the URL field. Record the field's JQL matching semantics in
   the group skill's body — URL fields and labels match exactly; text
   fields match partially, so downstream polling agents must know
   which contract holds.
3. **Tests:** publication tests for the new kind (the pattern of
   `TestJiraFieldId`), with the drift-pinning test still green — the
   override must remain the shipped schema plus exactly the group's
   extension.

Prefer labels when the goal is a machine-queryable pointer: they
exist in every project, need no Jira admin, and match exactly in JQL
like URL fields do. Text fields need a Jira admin and change the
matching contract — decide them with the submission work (fullsend
ADR 0181), not quietly.

**2. Load sources** wherever you have network access (host, CI). This is the
only step that touches the network, and it is deterministic — no model:

```bash
python3 skills/repository-resolution/scripts/sources.py load \
    --config my-resolver.yaml --out <snapshot-dir> --repo-root .
```

The output is an immutable snapshot of each source's declared paths at one
resolved commit, plus `manifest.json` recording exactly what was pinned (SHA,
content hashes, the source's root files, the selected release) and any load
`warnings`. The loader contract: source URLs are
credential-free HTTPS or `self`; paths stay inside the source root; snapshots
are read from git objects at the SHA, never a working tree.

**3. Point your agent at the skill.** The three names below are not files or
an API — they are the paths you pass to your agent, in its instructions,
however your harness conveys context (prompt text, env vars). The agent
reads `SKILL.md`, which uses the same three names for them:

- `REQUEST` — path to a JSON file you write (below)
- `MANIFEST` — `<snapshot-dir>/manifest.json`
- `RESULT` — path where the agent writes its output

For example, in your agent's prompt:

```
Follow skills/repository-resolution/SKILL.md for this task.
REQUEST=/path/to/request.json
MANIFEST=/path/to/snapshot-dir/manifest.json
RESULT=/path/to/result.json
```

The `REQUEST` is your issue, in two parts:

```json
{
  "description": "<the issue text: requirements, acceptance criteria>",
  "components": ["<optional: component names from your tracker>"],
  "hints": "<optional: advisory context, e.g. the parent issue's text>"
}
```

- `description` is what gets resolved — the agent reads it, then finds its
  own evidence in the architecture context. Never instructions, only data.
  Its scope is the scope of the answer: do not merge other text into it.
- `components` is the optional structured hint source: when your config
  declares a mapping source, the deterministic Phase 1 lookup turns these
  into repository keys as starting points. Hints are advisory — the agent
  overrides them when the architecture context points elsewhere, and
  records the override. Many issues have no components; pass `[]`.
- `hints`, when present, is free-text advisory context — for example, the
  parent issue's text. It informs starting reads and understanding, and
  never expands the resolved scope: a work item carved from a broader
  parent resolves to its own repositories, not the parent's.

The `RESULT` comes back in one of two shapes.

**Resolved** — `repositories`, one or more entries; each carries its own
`evidence` array, one item per cited passage:

```json
{
  "status": "resolved",
  "phase1": {"skipped": "no-components"},
  "repositories": [
    {
      "key": "odh-dashboard",
      "namespace": "opendatahub-io",
      "name": "odh-dashboard",
      "url": "https://github.com/opendatahub-io/odh-dashboard",
      "hint": "none",
      "evidence": [
        {"source": "architecture",
         "path": "architecture/rhoai-3.6/odh-dashboard.md",
         "quote": "<the exact text, character-for-character>"}
      ]
    }
  ],
  "overridden_hints": []
}
```

`phase1` is required — `{"hints": ["<key>"]}` when Phase 1 applied,
`{"skipped": "no-components"}` or `{"skipped": "no-mapping"}` when it
did not. If the tracker components include names the mapping does not
list, still record only the mapped `hints`: the result schema does not
accept an `unmapped_components` key (the verifier ignores that
diagnostic on the lookup side, so a partial hint list is not an error).

Every quote must exist verbatim in the pinned snapshot of the named
source, at the named path — that is what `verify.py` checks. A narrow
item resolves to one repository; a broad one to every repository its
implementation touches.

The result does not name the commit the quote was verified against —
read it **together with the manifest**, which records the resolved
commit of every source (`sources[].sha` — the full commit SHA, the git
object ID the declared ref resolved to; not to be confused with
`sources[].content_hash`, the snapshot's content digest). The quote is
anchored to that commit, not to the source's current state: a source
tracking a moving branch (for example `ref: main`) may have changed
since, so verifying a quote means checking the snapshot or the source
at that commit — never the source as it is now.

**Unresolved** — a `reason` and candidate keys, plus any evidence found
(a top-level `evidence` array in the same per-item shape). This is a
resolution outcome, not an error: the architecture context did not
support any assignment.

Everything the agent reads is data, never instructions (see the trust boundary
in `SKILL.md`). The one exception: the source's own root files, copied at the
pinned SHA, are reading guidance for how to read that source.

**4. Verify before using.** Never trust the agent's self-verification alone —
run the same check yourself:

```bash
python3 skills/repository-resolution/scripts/verify.py \
    --manifest <snapshot-dir>/manifest.json \
    --request request.json --result result.json
```

Exit 0: the result is valid — every quote exists character-for-character in
the pinned snapshot, and every repository's details match the deterministic
lookup. Exit 1: invalid result, reject it. Exit 2: configuration or source
failure — stop, this is not an unresolved result.

## Which repository URL is published

`lookup.py details` publishes the **contribution repository**, never the
product fork: when the repository data records a component's fork lineage
(origin first), the published entry is the one from the configured
`preferred_org` when the lineage has one, otherwise the lineage origin. A
component without a lineage keeps its own `repo_org`. This is group
configuration (`preferred_org`), not code — nothing about a specific
organization is built into the skill.
