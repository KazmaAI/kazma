## A pull request runs every test the handoff found by a file's name (2026-12-24)

**Developer** · A test that reads a changed template, script or page through a shared helper now runs on the pull request too.

The handoff already chose such a test. The pull request's plan, the Linux list and the coverage report left it out, so it could first fail in the merge queue.
