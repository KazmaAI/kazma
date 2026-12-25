## A test that failed stays failed when its process dies after it (2026-12-24)

**Developer** · The test runner writes a failure the moment it happens, so a crash in the test's teardown no longer hides it.

- `scripts/fast_test.py` knew a test's outcome only once its teardown had
  ended. A test that failed, and whose teardown then ended the process, was
  run again alone. When it passed there, the whole run was green.
- The failure is now in the process's own record at once. The retry still
  happens and is still reported. The run stays failed, and the totals count
  the test once, as failed.
- `test-recoveries.json` and the closing lines name the tests that had failed
  before the process ended.
- A test that passes and only then loses its process, in its teardown, fails
  the run as well: see "A retry that ran nothing no longer clears a crash".
