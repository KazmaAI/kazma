## The check before a push takes two minutes at most (2026-12-25)

**Developer** · `python scripts/prepush.py` runs Ruff, the changelog entry check and the tests near the change, and CI judges the rest.

The tests part takes the changed tests, the tests a path rule adds and the near tests while they fit its budget, then the functions that read a changed file and the short files' rule checks. It says what it left, and it is stopped after 90 seconds. Bandit and the README checks no longer run by default. The handoff report, the failure marks, the push hook and `scripts/collect_marks.py` are gone; `--quick` still runs the check, and an older clone's hook lets the push go and asks to be deleted. Linux and browser runs stay behind `--only`.
