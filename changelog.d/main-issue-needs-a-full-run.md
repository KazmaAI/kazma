## The "CI is failing on main" issue closes only after a full passing run (2026-12-24)

**Developer** · A green run that skipped the deep jobs no longer closes the issue about a failure on main.

A push whose commit the merge queue had already tested runs only the early jobs. It is green, and it used to close an issue that the nightly run had opened for the same commit.

Now a run closes the issue when all its jobs ran and passed, and each job the issue names started after that failure ended. A rerun of the failed jobs counts. The issue lists when each job failed, and keeps a job until it has passed.

A fix that lands through the merge queue closes the issue at once: the queue's run tested everything on that commit, and it is judged by the same rule. If its tests ran before the failure, the issue stays open until the nightly run, or until *Re-run all jobs* on the push run.
