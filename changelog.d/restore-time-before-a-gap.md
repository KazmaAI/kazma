## The database alert names the last safe restore time (2026-12-30)

**Install** · After database archiving was off for a while, the alert says you can restore up to the moment it went off.

A copy made after that moment doesn't move the time forward: for a later time you need a new base backup, which Kazma makes. When archiving comes on again, Kazma gives the first copy until its next check, about 15 minutes later, before it warns that copies are late.
