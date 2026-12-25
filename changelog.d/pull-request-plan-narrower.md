## Pull requests run fewer CI jobs (2026-12-25)

**Developer** · A pull request runs all 55 jobs only when it changes what decides the run itself.

A changed package initializer, shared test helper, removed Python file, product file no test names, or more than 150 paths now runs every unit test and only the browser and specialist jobs whose paths match. The CI runner's own tests run when `scripts/` changes. The merge queue still runs every job. The shard times are refreshed from the last full run.
