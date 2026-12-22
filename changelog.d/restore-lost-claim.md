## A restore that lost its lock at the start is not repeated over a newer one (2026-12-22)

**Documents** · Running the same replacement again refuses with exit code 4 when the first run lost the database before reading anything.

Before, that run left no record, so repeating it with `--replace-document-tables` could replace a restore that had finished in between and was already in use. The replacement is now recorded before the first read, and only an empty target continues it without review.
