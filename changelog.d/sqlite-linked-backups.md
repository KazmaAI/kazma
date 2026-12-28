## Backups follow a linked database to its newest changes (2026-12-28)

**Install** · A database that Kazma reaches through a link is saved with its newest changes, also after a crash.

On Linux and Mac the newest changes of a database lie beside the file itself, not beside the link. When Kazma had crashed and its data stood in a folder it may not write to, a backup or a move file missed them. A plain copy that breaks off no longer leaves half a file behind, and a file that was there before is never removed.
