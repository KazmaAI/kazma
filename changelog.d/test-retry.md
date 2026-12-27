## Chat can retry a test after a fix (2026-12-27)

**Chat** · After a successful edit, Kazma can rerun a test that stopped with an import error. Reading a file or saving a memory does not count as a change. Repeating a forbidden call still ends the turn.

The same test can fail this way at most five times per turn. Other loop checks can stop it sooner.
