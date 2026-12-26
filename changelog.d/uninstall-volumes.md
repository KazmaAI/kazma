## Uninstall saves container volumes before removing them (2026-12-26)

**Install** · `kazma uninstall --remove-data` puts a tar archive of each volume in the data folder before moving it aside.

This includes detached volumes on Kazma's Windows engine. If a backup fails,
Kazma keeps the unsaved volume and the engine. `--purge` skips volume backups.
