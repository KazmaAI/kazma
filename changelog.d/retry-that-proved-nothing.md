## A retry that ran nothing no longer clears a crash (2026-12-24)

**Developer** · The test runner counts a test as recovered only when the retry really ran it and it passed.

- A test that ended its process and was then skipped, or no longer collected,
  was reported as "passed only when run again alone", and the run was
  green. It is now "unresolved", named, and the run fails. The same holds for a
  test that fails as expected on the retry (`xfail`): only a call of that test
  that ran and passed clears its crash.
- A process that ends in a test's teardown leaves the test "unresolved", also
  when its setup had skipped it or failed, and no later pass clears it. pytest
  tells what a teardown found only when all of it has ended, so a fixture that
  failed just before was lost and the run was green. A teardown that had found
  nothing looks the same and is red too. The test still runs again, and the
  report says how it came out, or that no later run came to it.
- A process that is out of its time is not ended inside a teardown that can still
  end: the teardown gets as long as one test may take, what it finds is told, and
  the process ends after it. So does the end of a session whose tests have all
  ended. One that takes longer leaves its test "unresolved"
  too. `test-recoveries.json` says what ended each process (`ended_by`).
- A process whose record of results is damaged no longer ends the whole run with
  a traceback. Every line that can be read counts, and what the record lacks runs
  again. When the process also ended before pytest's own summary, a failure may be
  lost, and the run fails. The report shows the line that is not the runner's, and
  the file is kept as `damaged-*.jsonl` beside the report.
- The totals keep each phase that failed in any attempt. A test whose call
  failed first and whose teardown failed on the retry counts as both. One whose
  call passed and whose teardown failed is 1 passed and 1 error, as pytest says,
  whatever the retry makes of it. One that failed in its setup is 1 error, with
  no failed call beside it.
- Every attempt stays in `test-recoveries.json`. A crash, its repeat alone and
  the run that settled it were one entry before.
- Two crashes in two tests of one file are each answered. One was judged for both.
- A process that ended with no test under way owes no test. The files it had not
  finished run again, and a skip there is a skip.
- A long line of `=` in a test's output is read once when the failures are
  looked for, not once for each `=`. The same holds for repeated counts such as
  `1 passed` and for long numbers when the tally is looked for.
- A test name the console cannot encode no longer ends the run before its report.
  Nor does one that no UTF-8 file can hold end it before the job's summary, and
  a line break in a name starts no line of its own.
- A file is named as the cause of a crash only when one of its tests was under
  way, or it keeps dying by itself. A process that crashed
  as it exited blamed the last file it had finished. Its cause is now said to
  be unknown.
- A crash that came in a test keeps that test's file as its cause when another
  file later dies by itself.
- When every file of a crashed process runs alone, the report says how each
  came out.
- `tests/test_x.py` can no longer be taken for `kazma-core/tests/test_x.py`.
