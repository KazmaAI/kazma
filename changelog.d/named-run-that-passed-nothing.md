## A run of named tests that passed nothing is no longer green (2026-12-24)

**Developer** · `scripts/fast_test.py --files-from` ends with exit 2 when no test passed, and every run names the files that ran nothing.

- Tests that were all skipped, or all left out as slow, counted as a run. They
  now end with "suite ran no tests".
- Each file of which no test passed or failed is listed at the end as
  `ran nothing: FILE (N skipped, M deselected)`. The file given to
  `--durations-json` has the same list under `ran_nothing`. On GitHub a run of
  named files puts them in one warning.
- Of 2,566 test files, 29 run nothing in CI's Tests jobs: they need a database,
  Windows, a browser or another service, and one is all slow. A pull request
  that changes only such a file stays green. Its shard also runs one of the
  short checks every pull request runs.
