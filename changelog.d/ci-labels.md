## A label no longer restarts a pull request's CI (2026-12-23)

**Developer** · Adding or removing a label leaves the run in progress alone.

Any label used to cancel the run in progress and start another. The plan now reads the pull request's current labels when it runs. To ask for every job, add `full-ci` and push, or choose *Re-run all jobs* on the finished run.
