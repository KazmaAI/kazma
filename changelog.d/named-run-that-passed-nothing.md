## A run of named tests that passed nothing is no longer green (2026-12-24)

**Developer** · `scripts/fast_test.py --files-from` ends with exit 2 when no test ran, and every run names the files that ran nothing.

- Tests that were all skipped, or all left out as slow, counted as a run. They
  now end with "suite ran no tests". A test ran when its call passed or failed,
  so a file of expected failures did run.
- Each file of which no test's call passed or failed, one marked never to run
  among them, is listed at the end as
  `ran nothing: FILE (N skipped, M deselected)`. The file given to
  `--durations-json` has the same list under `ran_nothing`. On GitHub a run of
  named files puts them in one warning.
- Of 2,566 test files, 29 run nothing in CI's Tests jobs: they need a database,
  Windows, a browser or another service, and one is all slow. A pull request
  that changes only such a file stays green: every shard of a pull request also
  runs one short check that nothing can skip.
