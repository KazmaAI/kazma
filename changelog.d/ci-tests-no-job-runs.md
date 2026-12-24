## The handoff names tests that no CI job runs (2026-12-24)

**Developer** · A changed test marked slow is no longer said to run in the Tests job, which leaves it out.

The handoff asks pytest which tests of the changed files each job takes, so a mark given by an alias or a hook counts too. It prints "runs in no CI job: slow" with the test's name, or, for a file pytest cannot collect, that nothing here shows that any CI job runs it. Neither blocks: a green result simply says what it did not test.

A test that a job skips by a mark is not credited to it. pytest says so, collecting the file with that job's own settings, so it makes no difference how the mark got there. What a test decides while it runs is not known here, and the line says that. A job is credited with a file only where one of its commands runs it, and with one test where it names one.
