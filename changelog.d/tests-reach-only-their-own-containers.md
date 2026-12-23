## Tests cannot reach an install's Docker containers (2026-12-23)

**Developer** · A test run may use only the containers it made or that you named for it.

On a machine without `pg_dump`, a Postgres test asked the container `kazma-db` for it, which can be a live install's own
database. Tests now start with no database container. Every Docker command a test runs is also checked, and one that names
a container from before the run is refused and fails the test. To use your own container, set `KAZMA_DB_CONTAINER` together
with `KAZMA_TEST_ALLOW_REAL_DB=1`.
