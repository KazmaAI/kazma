## A browser shard where every test is skipped is red (2026-12-24)

**Developer** · A Playwright shard that passed no test now fails and says so.

It ended green when all of its tests were skipped, for example because the browser was missing. A whole run passes 645 browser tests and skips none, so a correct change never meets this.
