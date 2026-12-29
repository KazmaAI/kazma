## Run guard tests with simulated system checks (2026-12-29)

**Developer** · Two guard tests simulate Docker discovery and the response to an older server on the configured port.

They check for a single missing Docker notice and verify that the guard rejects the older server.
