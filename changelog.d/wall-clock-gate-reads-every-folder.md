## The wall-clock check reads every test folder (2026-12-24)

**Developer** · A test that holds elapsed time under a bound is now found in every folder pytest collects from, and when both clock readings were saved first.

`tests/test_no_wall_clock_bound.py` read only `tests/`. It now takes its folders from `testpaths` in `pyproject.toml`, so a new folder is read with no change to the check, and a listed folder that holds no Python file fails it.

`ended - started < 5` passed when the readings had been saved in names. A saved reading is now followed through a name, an attribute, a list, a dictionary, a loop or a helper of the file. One saved reading is enough: the other may be a fixture's, or what a stand-in wrote on itself.

The same bound said another way is found too: `ended < started + 5`, a difference of two dates, an `if` that fails the test, and a start saved by the module in capitals. The limit that ends a waiting loop is not such a bound.

The wider check read 78 more files and found ten such comparisons, in six files under `tests/`. Nine now show a state, a count or an exact moment. The tenth bound is the product's own deadline and says so on its line. `tests/fixtures/existing_wall_clock_bounds.txt` got no new line.
