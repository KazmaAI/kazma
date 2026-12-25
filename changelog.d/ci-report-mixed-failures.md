## The CI report advises a rerun only when every failed job is explained (2026-12-24)

**Developer** · `python scripts/ci_delivery.py review NUMBER` no longer lets one lost runner excuse another job's failure.

A rerun is advised only when each job that did not succeed is GitHub's own fault, a summary that failed only because of such a job, or a matrix job stopped because of one that had not failed by itself. A job that ran past its time limit is not such a one, although GitHub calls it cancelled: `cancelled_for_cause` names it. A job cancelled for any other reason, one that never started and an ending the report does not know all mean "repair". So does a failed summary when GitHub does not show the failed step that reads the other jobs.

The new `unexplained` list names the jobs that need a look. A run that could not start now counts as a failed commit, and so does one that the next push cancelled after a job's step had already failed.

`ran_again` now has one row for each file that ran again, with every attempt and all the runner recorded of it. The row names the test that came out worst, so one test that passed hides no other, and says how many tests of the file ran again and what had ended the process. A process's record of results that something else wrote into is named, and its copy is in the shard's artifact.
