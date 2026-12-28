## A failed move restores SQLite settings, workspaces and files (2026-12-28)

**Install** · If a file cannot be copied, the import names it and stops before installing the document store.

Kazma keeps the previous SQLite settings database in the backup folder and reports any files it could not put back. A relative `--workspace` now starts at the folder where you ran the command.
