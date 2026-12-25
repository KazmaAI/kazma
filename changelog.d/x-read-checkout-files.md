## The X read check follows the checkout (2026-12-24)

**Developer** · The check for duplicate X read reservations now uses Git's list of tracked and new Python files.

An ignored backup of the client could make the check report two extra callers. A regression test keeps the backup beside a tracked caller and a new, unstaged caller and checks that both real callers are found.
