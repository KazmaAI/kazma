## The handoff names tests that no CI job runs (2026-12-24)

**Developer** · A changed test marked slow is no longer said to run in the Tests job, which leaves it out.

The handoff asks pytest which tests of the changed files each job takes, so a mark given by an alias or a hook counts too. It prints "runs in no CI job: slow" with the test's name, or, for a file pytest cannot collect, that nothing here shows that any CI job runs it. Neither blocks: a green result simply says what it did not test.

A test that always skips is run by no job, whatever other marks it has, and is named the same way. A job that names one test of a file is credited with that test alone.
