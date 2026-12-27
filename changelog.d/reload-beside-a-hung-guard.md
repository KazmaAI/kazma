## Reload waits for a slow guard and checks the lock before stopping Kazma (2026-12-27)

**Install** · While a guard holds the lock, only the guard can stop the server for a reload.

If the guard does not answer, the command asks the operating system to start supervision. It waits for a starting guard and explains how to recover if the guard stays silent.
