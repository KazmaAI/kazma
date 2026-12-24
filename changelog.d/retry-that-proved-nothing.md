## A retry that ran nothing no longer clears a crash (2026-12-24)

**Developer** · The test runner counts a test as recovered only when the retry really ran it and it passed.

- A test file that ended its process and was then skipped, or collected
  nothing, was reported as "passed only when run again alone", and the run was
  green. It is now "unresolved", named, and the run fails.
- Every attempt stays in `test-recoveries.json`. A crash, its repeat alone and
  the run that settled it were one entry before.
- A file is named as the cause of a crash only when one of its tests was under
  way, it was being collected, or it died by itself. A process that crashed as
  it exited blamed the last file it had finished. The cause is now said to be
  unknown.
- When every file of a crashed process runs alone, the report says how each
  came out.
- `tests/test_x.py` can no longer be taken for `kazma-core/tests/test_x.py`.
