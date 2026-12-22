## Pre-push shows which tests GitHub will run (2026-12-22)

**Developer** · Pre-push checks the changelog and reports local and GitHub test assignments before submission.

Changed unit tests and required local checks run outside the additional test budget. A failed test stays visible after a successful retry. Run `python scripts/prepush.py --verify-report` to check the saved result against the current commit and base.
