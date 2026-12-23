## Browser shards are balanced by the file that ran each test (2026-12-23)

**Developer** · The time of a shared browser test counts for the file that ran it, not for the helper it is written in.

One full run credited 477 seconds to fourteen helper modules. The table of durations drops names that are no test file, so the shards were balanced as if those tests took no time. The next refresh of the table corrects the balance.
