## A test run that needed a retry says so (2026-12-23)

**Developer** · Every process that died and every test that passed only on its retry is named.

`scripts/fast_test.py` ends such a run with "NOT CLEAN" and the list. On GitHub it
also adds warnings and a block in the job's summary, and writes
`test-recoveries.json`. The run is still green when the one retry passes, unless
the process had ended by itself, or by the test's own limit, in its teardown.
