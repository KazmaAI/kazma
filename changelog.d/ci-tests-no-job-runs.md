## The handoff names tests that no CI job runs (2026-12-24)

**Developer** · A changed test marked slow is no longer said to run in the Tests job, which leaves it out.

The handoff prints "runs in no CI job: slow" with the test's name, and its report keeps the list under `in_no_job`. It blocks nothing: a green result simply says what it did not test.
