## Moving old memory over again keeps ended facts ended (2026-12-22)

**Memory** · The recovery command for memory from before August 2026 no longer puts back, as current, a fact that had ended and was archived.

Archiving an ended fact leaves its id free, so running the command a second time used to add the fact again. The command now checks the archive first.
