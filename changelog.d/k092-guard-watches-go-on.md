## The guard starts the engine again after its disk was moved (2026-12-25)

**Install** · If Kazma's Docker engine was already down when `kazma setup data-folder` began, the guard starts it after the move, or tells you.

A pause file with the wrong content now holds Kazma until it is removed, as an unreadable one always did, and `--pause --ttl` refuses a time that has no end date, such as `inf`. A damaged document worker record in the guard's state file no longer ends the guard at every start. While Windows shuts down the guard no longer starts the document worker or the database service; if the shutdown is called off, it starts them again.
