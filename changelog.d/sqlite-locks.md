## Keep SQLite locks during file checks and copies (2026-12-27)

**Install** · Backups, migration exports and space recovery now keep the running agent’s SQLite locks intact.

Kazma reads checkpoint marks through SQLite and includes committed changes from the write-ahead log when copying databases found among other files.
