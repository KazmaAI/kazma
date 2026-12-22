## Document failure tests get dedicated Postgres servers (2026-12-22)

**Developer** · Both lock modes isolate document tests from server-wide role changes.

The document workers balance the slowest cases using measured times. A missing, skipped or repeated case fails verification. All four jobs feed the existing Postgres check.
