## Tests that share one Postgres server may not change it (2026-12-23)

**Developer** · A check refuses a role, server setting, fixed database name or ended session in the document failure matrix.

Three processes run the matrix on one server, each in its own database. The check reads the matrix and the test helpers it
uses. New databases must take their name from `secrets`, because the matrix makes `uuid4` count in order, and a test may
end only its own connection's session.
