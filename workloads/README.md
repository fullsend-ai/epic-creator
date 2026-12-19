# Workload descriptors

Validated in-repo registry for pluggable planning workloads (ADR 0166,
fullsend#9965). Each workload is a YAML file validated against
`workloads/_schema/workload.schema.json`. Shared keys align with the
vocabulary in `rfe-creator` / `strat-creator` (`types/<name>/type.yaml`).

## Defaults

`workloads/_defaults.yaml` holds the registry's default values — data,
not code. A descriptor may omit any key listed there; the loader fills
it from that file before schema validation.

The dividing line is station vs workload: defaults cover what Epic
Creator itself owns regardless of the workload — the issue type it
creates (`Epic`), how it links (`Blocks`), its `epic-creator-*` output
labels, the processed marker, the upstream station's approval labels,
and the descriptor `version`. What a workload genuinely chooses —
source project and issue type, `source.content` (the content mode),
`skip_policy`, `handoff_type`, `identity_fields`, the submission
project, and the whole `planning` block — stays explicit in each
descriptor.

Values are templates: `{name}` refers to the descriptor's own field of
that name in the same block, so the default `id_pattern`
(`^{project}-\d+$`) derives from the descriptor's `source.project`.
Placeholders that name no field (e.g. `{key}` in
`attachment_template`) stay literal and are substituted per issue at
fetch time. Dict defaults merge per key — a descriptor overriding one
submission label keeps the other four; explicit values always win.

`attachment_template` is matched exactly (only `{key}` is substituted,
and the whole filename must match) under a bound workload in the
`attachment` and `attachment-else-description` content modes, so an
attachment named for a different issue is never picked as this
issue's strategy body. The `combined` mode is the exception (qodo
review, AISDLC-991 WI-12): its contract is that everything on the
ticket is content, so every Markdown/text attachment is included and
`attachment_template` does not filter. The legacy flow (no bound
workload) is deliberately wider — it matches any
`RHAISTRAT-<n>-strategy.md` revision on the issue, preserving the
pre-workload behavior byte for byte (round-2 #5, AISDLC-991 WI-12).

A changed default changes the effective descriptor, so its digest —
and any run bound to it — changes too.

**Schema widening** (AISDLC-991 WI-16): the digest covers the
descriptor's merged data, not the schema itself. Two distinct cases:

- A **schema-only widening** (a new optional field, no default added)
  leaves every existing descriptor's digest unchanged — previously
  invalid descriptors may newly load, but bound runs are unaffected.
- Adding a **default** for a new field in `_defaults.yaml` changes the
  effective descriptor of every workload that lacked the field — their
  digests change, and runs bound before the change fail their next
  boundary re-check. That is not a bug; it is the binding working.
  Plan it like any default edit: land it deliberately and re-init
  affected bound runs.

Either way, a new field must be schema-optional (a required field would
reject yesterday's descriptors at load). Anything that changes the
effective descriptor — a default edit, a field rename, a
required-with-default — is a digest change: re-init bound runs.
