## The document failure matrix no longer waits for the disk (2026-12-23)

**Documents** · The test that fails every step of a document backup finishes well inside its limit on a busy runner.

A matrix made about 66,000 disk flushes, and on a disk other programs were writing to they took 773 of 983 seconds. One test passed its 120 s limit in CI on 22 December and 54 other files had to run again. A flush is still a step that is counted and failed, but none reaches the disk: no cell cuts the machine's power, so nothing a cell reads depends on one. The long shares of the SQLite matrix run in parts whose cells add up to the whole, none far longer than the others. A backup made after a failure is recognised by its name, not by a time the machine's clock may set back.
