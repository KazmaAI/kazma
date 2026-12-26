## Engine removal previews leave the engine and its data intact (2026-12-26)

**Install** · `kazma setup engine --remove` now shows what it would remove with `--check` or `--dry-run`.

On Windows, the preview lists the installed parts and reports when only leftovers would be removed.
It exits successfully without asking for confirmation or removing anything, even with `-y --force`.
Previewing an interrupted move from Docker Desktop also leaves recovery for the next run without preview flags.
