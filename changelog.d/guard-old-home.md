## Guard pauses stay cleared after resume (2026-12-27)

**Install** · A new guard no longer treats another install's server as its own.

The guard ignores pauses stored only in `~/.kazma` and logs a warning at startup.
Use `--pause` in the updated install before starting the guard if maintenance is still underway.
