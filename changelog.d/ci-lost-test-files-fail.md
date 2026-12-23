## A test file that never ran can no longer pass (2026-12-23)

**Developer** · Test files that failed to import or lost their process now fail the run.

Four ends were read as a pass by `scripts/fast_test.py`: a file that could not be
imported, a test that stopped pytest, a process killed with exit 137 or 143, and
pytest's own internal error. A failure seen before its process died was also
forgotten when the second run passed. Each is now a failure, and a planned file
without any result fails the run whatever the reason.
