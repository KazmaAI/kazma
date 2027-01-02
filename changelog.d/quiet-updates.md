## Idle checks leave unchanged files alone (2027-01-02)

**Install** · Kazma skips writes when crawl checks find no changes, the settings copy is current or the memory mirror queue is empty.

After an update, Kazma waits quietly for the broker to switch to an image already built for this code.
The updater clears empty package records before checking imports and skips records without a package name.
