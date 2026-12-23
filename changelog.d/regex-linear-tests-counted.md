## Linear-pattern tests count work instead of time (2026-12-23)

**Developer** · The 59 hostile inputs of the regex tests are held by counted work, and the search for patterns runs once per test.

Each claim searched every loaded module for patterns five times, which took a test to its 120 s limit in CI on 18 and 20 December. The search is now shared. Two old patterns with large bounds are compared with their replacements at the same small sizes, where they took 19 s each before. A coarse ceiling remains for work the count cannot see, on the thread's processor time.
