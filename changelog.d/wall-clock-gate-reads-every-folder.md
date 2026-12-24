## The wall-clock check reads every test folder (2026-12-24)

**Developer** · A test that holds elapsed time under a bound is now found in every folder pytest collects from, and when both clock readings were saved first.

`tests/test_no_wall_clock_bound.py` read only `tests/`. It now takes its folders from `testpaths` in `pyproject.toml`, so a new folder is read with no change to the check, and a listed folder that holds no Python file fails it.

`ended - started < 5` passed when both readings had been saved in names. A reading is now followed through a name, an attribute, a list, a dictionary or a helper of the file.

The first wider scan read 78 more files and found no such assert, so it added no line to `tests/fixtures/existing_wall_clock_bounds.txt`.
