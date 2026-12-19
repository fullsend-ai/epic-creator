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

A changed default changes the effective descriptor, so its digest —
and any run bound to it — changes too.

**Schema widening** (AISDLC-991 WI-16): the digest covers the
descriptor's own data, not the schema, so widening the schema (new
optional fields) does not by itself re-bind or refuse existing runs —
their descriptors hash the same. Two rules keep that true: a new field
must be optional with its default supplied through `_defaults.yaml`
(a required field would reject yesterday's descriptors at load), and
merging a new default must not change the effective value of an
existing descriptor (a run bound before the widening would otherwise
fail its boundary re-check for a change it never made). Anything that
DOES change the effective descriptor — a default edit, a field rename,
a new required-with-default — is a digest change: re-init bound runs.
