## Pull requests that run only the affected tests are planned again (2026-12-23)

**Developer** · The step that selects a pull request's tests no longer needs an installed package.

CI selects the affected tests before it installs anything. That step had come to import pytest, so the next pull request
with a partial test plan would have failed before a single test ran. Every pull request since then had taken the full plan,
which hid it. Scripts that a workflow runs before an install are now run in the tests on a Python with no packages.
