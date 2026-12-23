## The CI report counts a red run that was cancelled by the next push (2026-12-23)

**Developer** · `python scripts/ci_delivery.py review NUMBER` now sees failures that an early push used to hide.

A run cancelled while a job was already red counts as a failed commit, so the stop after two failed repairs can no longer be passed by pushing early. In a sample of 43 cancelled runs, 17 had a failed job.

The report also names jobs that failed because GitHub was unreachable or the runner was lost, where one rerun is the right answer, and lists tests that passed only on a second run inside a job.
