## A skipped CI job can no longer skip the tests behind it (2026-12-23)

**Developer** · Every deep CI job now states its whole condition instead of relying on GitHub's implied one.

On 22 December a job skipped on pushes silently skipped every test on `main`. A deep job now runs exactly when the run is not cancelled, the plan succeeded and the plan asks for it. Tests trace all four events through success, failure, cancellation and a plan with no browser file to each required check.

A pull request that needs no browser file no longer starts a browser runner. `Playwright smoke` passes only when the plan itself left the shards out.
