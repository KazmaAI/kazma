## A test that no CI job runs is refused (2026-12-25)

**Developer** · The `Tests` check now fails when a test it skips runs in no other job and no reason is written down.

A skipped test looked the same as a passing one, so about 350 tests ran nowhere
for weeks. `scripts/ci_reach.py` reads what each unit shard skipped and looks for
the job that runs it. A test that only a person can run needs its reason there.
