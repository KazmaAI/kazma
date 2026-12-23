## Postgres test processes no longer stop each other at random (2026-12-23)

**Developer** · The processes that run side by side on one checkout no longer share pytest's cache folder.

Each one created the folder under a temporary name. Another process that was listing files at that moment stopped with an
internal error, and the job failed for no reason in the code.
