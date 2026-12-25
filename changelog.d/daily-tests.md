## Tests with a real Chroma, Neo4j and Postgres upgrade run daily (2026-12-25)

**Developer** · The 72 tests that need Chroma, a real Neo4j, web push or a real Postgres upgrade now run once a day.

They skipped in every run, because no job had the package or the server. The new
`Daily tests` workflow has them, and a test that does not run fails it. While it
fails, one GitHub issue says so, and it closes itself when they pass again.
