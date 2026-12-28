## Backups follow a linked database to its newest changes (2026-12-28)

**Install** · A database that Kazma reaches through a link is saved with its newest changes.

On Linux and Mac the newest changes of a database lie beside the file itself, not beside the link. After a crash, in a folder that Kazma may not write to, a backup or a move file now takes them too for a database whose name doesn't end in `.db`. For a `.db` database that SQLite can't open, nothing changes. A plain copy that breaks off no longer leaves half a file behind, and a file that was there before is never removed.
