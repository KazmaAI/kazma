## The test durations come from a run that measured them all (2026-12-24)

**Developer** · The weekly refresh takes the newest green CI run that still holds every shard's durations.

It took the newest green run of a push, the merge queue or the schedule. A push the queue had already tested runs no shard, so the refresh could pick a run with no durations.

A download that lacks a shard, holds an unreadable or empty one, or covers less than nine tenths of the files in the table is refused. The table and its `measured` line stay as they were. Before, old numbers were written back as that run's.

Which shards make a complete set is the full plan's own answer, and a test holds the artifact names of `ci.yml` to it. The refresh can be started from any folder.
