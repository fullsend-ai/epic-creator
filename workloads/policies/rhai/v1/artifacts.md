# artifacts — RHAI v1 policy

The workload's artifact contract: what the decomposition writes, where,
and how. Stage procedure lives in the decompose policy; this file is
the naming and tooling rules every stage shares.

## Layout

```
artifacts/
  strat-tasks/{ID}.md                    # fetched strategy (frontmatter + body)
  epic-tasks/{ID}-ENNN.md                # one file per epic
  epic-tasks/{ID}-decomposition.md       # summary: DAG, traceability, flags
  epic-tasks/{ID}-ENNN-ai-signals.md     # AI-implementability rationale, per epic
  epic-reviews/{ID}-decomp-review.md     # adversarial review
```

- Epic IDs are `{ID}-E001`, `{ID}-E002`, … in decomposition order.
- Conditional branches write `{ID}-BRANCH-<name>-ENNN.md` — the branch
  prefix is part of the epic ID everywhere it appears, including
  repository-resolution request/result files.
- AI signal rationale goes in the separate `-ai-signals.md` file, one
  per epic, as a Signal/Value/Rationale table — never in the epic body.

## Frontmatter

All task and review files carry YAML frontmatter and must be written
through the frontmatter CLI — never by hand:

```bash
python3 scripts/frontmatter.py schema epic-task
python3 scripts/frontmatter.py set <path> field=value ...
python3 scripts/frontmatter.py read <path>
```

The schemas (`strat-task`, `epic-task`, `decomp-review`) are the
producer contract: an unknown component or a missing required field
fails validation rather than surfacing at submission.

## Completion

Each stage has its own completion signal, and the poller reads only
these: FETCH completes when the strategy file exists; DECOMPOSE
completes via the `decompose_complete=true` sentinel on the
decomposition summary, which `scripts/check_decomposition.py
--set-complete` writes only on a fully passing run (the triage path,
decompose Step 0, sets it with the frontmatter CLI); REVISE via
`revised=true` on the summary, written exactly once as the final
action. Sentinels go through the frontmatter CLI or that script, never
by hand.
