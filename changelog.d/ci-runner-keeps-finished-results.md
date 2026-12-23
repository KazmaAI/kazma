## One slow test no longer costs a CI shard half an hour (2026-12-23)

**Developer** · When a test process dies, its finished results stand and only the rest runs again.

Each test's outcome is written the moment the test ends (`scripts/fast_test_results.py`).
Before, one test over its 120-second limit lost the results of 54 other files:
they all ran again after the last chunk, and a 500-second shard took 2,167 seconds.
Now the unfinished files run at once beside the other chunks, and the slow test
gets its one retry alone when no chunk is running. If it is too slow again, it
fails by its own name.

After a native crash, the finished files run once more if the suspected file
does not crash alone, because one of them may have left the cause behind.

A process's time budget is now three times what its files took on CI, and at
least 900 seconds. It counted files before, and cut a slow runner off at 95%.
