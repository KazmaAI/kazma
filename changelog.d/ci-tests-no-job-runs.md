## The handoff names tests that no CI job runs (2026-12-24)

**Developer** · A changed test marked slow is no longer said to run in the Tests job, which leaves it out.

The handoff asks pytest which tests of the changed files each job takes, so a mark given by an alias or a hook counts too. It prints "runs in no CI job: slow" with the test's name, or, for a file pytest cannot collect, that nothing here shows that any CI job runs it. Neither blocks: a green result simply says what it did not test.

Each job's answer is one collection of the file, with that job's own settings, system and marker expression: a job runs a test only when the collection selects it and it carries no skip there. It makes no difference how a mark got there. A skip that hangs on the system, a `skipif` as well, is worked out for the job's own system, not this PC's. Where it also hangs on something of this machine, or on a value nobody can work out, the test is called unknown, and nothing is refused for it. What a test decides while it runs is not known here, and the line says that. A job is credited with a file only where one of its commands runs it, and with one test where it names one. A job whose command does not say which files it runs, with a variable or a folder, may run any: the test is then called unknown, with the job's name, and nothing is refused for it.
