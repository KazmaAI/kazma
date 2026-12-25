## The test runner can run single tests of a file (2026-12-23)

**Developer** · `fast_test.py --files-from` now takes pytest ids beside whole test files.

The chosen tests of one file run in one process, so its module fixtures run once,
and they are retried, isolated and reported as a file is. A chosen test that no
longer exists fails by its name and stops no other test. A file that is also
named whole runs whole.
