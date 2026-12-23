## The table that balances CI's shards is refreshed weekly (2026-12-23)

**Developer** · The weekly refresh now takes every test file's duration from the newest full CI run.

The table lacked 283 of 2,557 test files, one of them 406 seconds long. A test
fails when more than 10% are missing or when it names a file that is gone, and
says the command to run: `python scripts/refresh_repository.py --durations`, or
`--drop-gone-durations` for a removed file.
