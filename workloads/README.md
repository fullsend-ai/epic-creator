# Workload descriptors

Validated in-repo registry for pluggable planning workloads (ADR 0166,
fullsend#9965). Each workload is a YAML file validated against
`workloads/_schema/workload.schema.json`. Shared keys align with the
vocabulary in `rfe-creator` / `strat-creator` (`types/<name>/type.yaml`).

## Defaults

`workloads/_defaults.yaml` holds the registry's default values — data,
not code. A descriptor may omit any key listed there; the loader fills
it from that file before schema validation. Values are templates:
`{name}` refers to the descriptor's own field of that name in the same
block, so the default `id_pattern` (`^{project}-\d+$`) derives from the
descriptor's `source.project`. Placeholders that name no field (e.g.
`{key}` in `attachment_template`) stay literal and are substituted per
issue at fetch time. A changed default changes the effective descriptor,
so its digest — and any run bound to it — changes too.
