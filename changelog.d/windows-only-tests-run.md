## The Windows-only tests run in CI (2026-12-25)

**Developer** · The 127 tests that need Windows now run in CI, in a job of their own.

They skip on every other system, and the jobs that collected them run Linux, so
they ran in none. `scripts/ci_reach.py windows` finds them by their skip
conditions. The job runs on a pull request that touches them or the code they
cover, and always in the merge queue. One that does not run fails it, and
`Tests` reads its result.
