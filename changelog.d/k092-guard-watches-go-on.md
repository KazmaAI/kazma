## The guard starts the engine again after its disk was moved (2026-12-25)

**Install** · If Kazma's Docker engine was already down when `kazma setup data-folder` began, the guard starts it after the move, or tells you.

A pause file with the wrong content now holds Kazma until it is removed, as an unreadable one always did. A damaged document worker record in the guard's state file no longer ends the guard at every start. A database service that stops with Windows is started again if the shutdown is called off.
