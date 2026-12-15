#!/usr/bin/env python3
"""Collect error IDs for retry."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from artifact_utils import read_frontmatter


def main():
    all_ids_file = "tmp/pipeline-all-ids.txt"
    if not os.path.exists(all_ids_file):
        print("No pipeline-all-ids.txt found", file=sys.stderr)
        sys.exit(1)

    with open(all_ids_file) as f:
        all_ids = [line.strip() for line in f if line.strip()]

    error_ids = []
    stale_reviews = []

    if os.path.exists("tmp/pipeline-retry-ids.txt"):
        # A previous collection crashed partway through. The retry set is
        # already fixed: use the saved list and never recompute it, so a
        # crash anywhere in this script — including between the retries —
        # resumes deterministically.
        with open("tmp/pipeline-retry-ids.txt") as f:
            error_ids = [line.strip() for line in f if line.strip()]
        stale_reviews = [f"artifacts/epic-reviews/{eid}-decomp-review.md"
                         for eid in error_ids]
    else:
        for strat_id in all_ids:
            decomp = f"artifacts/epic-tasks/{strat_id}-decomposition.md"
            review = f"artifacts/epic-reviews/{strat_id}-decomp-review.md"

            if os.path.exists(review):
                try:
                    data, _ = read_frontmatter(review)
                except Exception:
                    # An unreadable review cannot be produced by a healthy
                    # revise flow; treat it as retryable and drop it so the
                    # retry can re-review the id fresh.
                    data = None
                if data is None or data.get("error"):
                    error_ids.append(strat_id)
                    # An error-flagged review is terminal for the poller
                    # (check_id returns "error", never "pending"), so a retry
                    # would never re-launch the review wave for this id.
                    # Mark it stale here and remove it once the retry list
                    # is durably written and the state is updated.
                    stale_reviews.append(review)
                    continue

            if not os.path.exists(decomp):
                error_ids.append(strat_id)

    if error_ids:
        os.makedirs("tmp", exist_ok=True)
        # Write the retry list atomically (temp + rename) so a crash during
        # the write cannot leave a truncated list behind: the next run
        # either sees the complete previous list or no file at all, and
        # the no-file case recomputes from scratch.
        retry_tmp = "tmp/pipeline-retry-ids.txt.tmp"
        batch_tmp = "tmp/pipeline-batch-1-ids.txt.tmp"
        with open(retry_tmp, "w") as f:
            for eid in error_ids:
                f.write(f"{eid}\n")
        with open(batch_tmp, "w") as f:
            for eid in error_ids:
                f.write(f"{eid}\n")
        os.replace(retry_tmp, "tmp/pipeline-retry-ids.txt")
        os.replace(batch_tmp, "tmp/pipeline-batch-1-ids.txt")

        # Update the state first: on rerun the retry set is already fixed
        # above, so setting the same values again is safe. Deleting the
        # reviews last means the deletion is never the point at which a
        # crash loses the recorded error.
        import yaml
        state_file = "tmp/pipeline-state.yaml"
        if os.path.exists(state_file):
            with open(state_file) as f:
                state = yaml.safe_load(f) or {}
            # Set unconditionally: on a fresh run retry_cycle is 0 and
            # becomes 1; on a crashed rerun it is already 1, and writing
            # 1 again is a no-op. Never increment past 1, or the
            # BATCH_DONE error-scan guard (retry < 1) would misbehave.
            state["retry_cycle"] = max(state.get("retry_cycle", 0), 1)
            state["batch"] = 0
            state["total_batches"] = 1
            # Write the state atomically (temp + rename), matching the
            # retry-list write: a crash mid-write cannot leave an empty or
            # partial state file that the rerun would load as {}.
            state_tmp = state_file + ".tmp"
            with open(state_tmp, "w") as f:
                yaml.dump(state, f, default_flow_style=False, sort_keys=False)
            os.replace(state_tmp, state_file)

        for review in stale_reviews:
            try:
                os.remove(review)
            except FileNotFoundError:
                pass
            except OSError as exc:
                # The retry batch is already fixed and saved; leaving a
                # stale terminal review behind means this id can never
                # re-review, and the only retry cycle is silently spent.
                # Stop loudly so the underlying problem gets fixed, then
                # rerun — the saved retry list makes that deterministic.
                print(f"error_collect: could not remove stale review"
                      f" {review}: {exc}. Stop the run; fix the underlying"
                      " problem and rerun.", file=sys.stderr)
                sys.exit(1)

    print(f"ERRORS={len(error_ids)}")
    if error_ids:
        print(f"Retry IDs: {' '.join(error_ids)}")


if __name__ == "__main__":
    main()
