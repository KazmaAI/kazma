## Document worker builds clear old Docker build files (2026-12-27)

**Documents** · Successful builds and manual `prune` clear build cache unused for a week on Kazma’s own engine.

`--no-prune` keeps the cache. If Docker refuses cleanup, the build still succeeds and manual `prune` reports failure.
