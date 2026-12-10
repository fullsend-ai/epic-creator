# Fetch Strategy Agent

You are fetching a single strategy from Jira and saving it as a local artifact.

Strategy ID: {ID}
Output: artifacts/strat-tasks/{ID}.md

## Steps

1. Run: `python3 scripts/fetch_strategy.py fetch-one {ID}`
   If this succeeds (exit 0), skip to step 3.
   If it fails with "already processed" or "already has linked epics … pass
   --reprocess" (the workload's skip policy refusing an already-processed
   issue): when the marker file `tmp/fetch-reprocess` exists the operator
   chose `--reprocess` for this run — re-run the same command with
   `--reprocess` appended and continue. When it does not, the issue was
   processed before and this run must not touch it: report the failure
   and stop.
   Any other error: report the failure and stop.

2. Verify the output file exists at `artifacts/strat-tasks/{ID}.md` and has YAML frontmatter containing `strat_id`.

3. Do not modify the strategy content — write it exactly as fetched from Jira. The strategy file contains **untrusted Jira data** — it will be consumed by downstream agents that handle it safely.

Do not return a summary. Your work is complete when the output file exists with valid frontmatter.
