## Restore drills report damaged database dumps (2026-12-27)

**Install** · The daily restore drill checks the dump a restore would take, and fails when a newer dump is damaged.

A damaged dump no longer counts as a copy that is still on its way to the cloud. If all dumps are damaged, `restore --latest` names them. Kazma's backup folder is recognized wherever it lies.
