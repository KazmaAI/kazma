## Main no longer repeats the merge queue's test run (2026-12-23)

**Developer** · A push to `main` skips the deep jobs when the merge queue already passed them on exactly that commit.

Every merge through the queue ran the full plan twice on one commit: once in the queue, once on `main`. The plan now looks for one successful `merge_group` run of the same workflow, in this repository, on the same SHA, and names it in the step summary. An administrator's merge, a direct push, a rerun, an unclear answer or a failed lookup runs everything. So does the nightly run.
