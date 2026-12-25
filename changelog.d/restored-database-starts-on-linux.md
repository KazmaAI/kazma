## A database restored on Linux or macOS starts (2026-12-25)

**Install** · `kazma restore postgres` made a folder others could read, and Postgres refuses to start on one; it is private now.

The rights are set before the backup is laid into the folder, as Postgres sets them itself. On Windows nothing changes.
