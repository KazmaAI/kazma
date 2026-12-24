## The handoff claims no more than it saw (2026-12-24)

**Developer** · `scripts/prepush.py` fails a changed test that ran nothing and that no CI job runs, and never says "ready for CI" while the push would be refused.

- A changed test file of which every test was skipped counted as checked. The
  part now fails and names the file, unless another CI job runs it or the
  handoff already says it runs in none.
- A test that only this system skips is not refused. The last lines say
  "not checked", with the file, and which CI job can show that it passes. A file
  no job is known to run is said once, and refused by neither part.
- The Linux container is as the Tests job is. A changed test that runs nothing
  in it must pass here instead.
- The last line is the push hook's own answer. When the hook would refuse the
  commit, the handoff says NOT READY with the hook's reason and ends with 1,
  also when every part passed. A handoff over uncommitted changes is one case.
- A refused push names one thing to run. It used to add "Run
  python scripts/prepush.py" after a reason that already said something else.
