## A test skipped on its second run is not "passed alone" (2026-12-24)

**Developer** · The handoff says a failed test passed when run alone only when that run shows the test running and passing.

- The second run ended without a failure when it skipped the test, and that was read as a pass. The browser part did the same for a whole file.
- The second run now goes through `scripts/fast_test.py`, whose record names each test's outcome. Each case of a parametrized test answers for itself.
- A test the runner itself already ran again keeps the runner's verdict. The
  handoff no longer prints its own above it.
- As before, a pass on the second run clears nothing: the part has failed.
