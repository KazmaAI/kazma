## Restore protects readable memory (2027-01-01)

**Memory** · If a backup contains damaged facts and Kazma can read your memory, Restore leaves it unchanged and asks you to choose another copy.

You can still restore a copy with a damaged search index. If Kazma cannot open your memory, it can restore a partly damaged copy and tells you about the damage.

Cleanup uses the time in each backup's name and removes the backup's SQLite log and shared memory files with it.
