## Restore drills report damaged database dumps (2026-12-27)

**Install** · The daily restore drill checks the dump a restore would take, and fails when a newer dump is clearly damaged or can't be read.

Clearly damaged means that it doesn't begin as a dump or is almost empty; damage inside a dump is found by the weekly drill. A damaged dump no longer counts as a copy that is still on its way to the cloud. `restore --latest` names the dumps it passes over. Kazma's backup folder is recognized wherever it lies.
