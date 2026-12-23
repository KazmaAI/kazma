## A full test run in a worktree tests that worktree's code (2026-12-23)

**Developer** · `scripts/fast_test.py` run in a linked worktree now imports the worktree's own packages.

Run directly, it imported the packages installed from the main checkout. The
handoff (`scripts/prepush.py`) and `scripts/wt_pytest.py` already did this.
