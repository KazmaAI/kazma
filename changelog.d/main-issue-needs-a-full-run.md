## The "CI is failing on main" issue says what GitHub's runs say (2026-12-24)

**Developer** · The issue about main is worked out anew from every CI run of main's newest commit.

It used to follow one notification at a time. A green push that skipped the deep jobs, because the merge queue had tested its commit, closed an issue that the nightly run had opened. A late notification could open it again.

Now each job is as its newest run on that commit ended. Pushes, nightly runs and the merge queue's own run all count. A run that somebody cancelled takes back no earlier result, and counts only for a job in which a step had already failed. A job that ran past its time limit did fail, although GitHub calls it cancelled too, and the issue says so. So did a run that GitHub could not start, whose jobs stay queued. The issue is open while a job failed in its newest run, and names those jobs with links. It closes when every job has passed, each shard of a split job included (a summary that was red only over other jobs does not hold it open), so a fix that lands through the queue closes it at once. A run whose list from GitHub lacks a job never closes it.

When main moves on, the older commit's failures stay in the issue until a run of the new commit has finished. When main moves while the answer is worked out, it is worked out again for the new commit. If GitHub's answer cannot be read, or does not show the end of the finished run yet, nothing changes and the run's summary says why.

Notes written below the marked line of the issue are kept. Nothing written in the issue changes the answer.
