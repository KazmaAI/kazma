## Two guards no longer end each other's Kazma (2026-12-25)

**Install** · A second guard leaves Kazma alone while the first one is at work, also while that one waits for a stuck Kazma to stop, and takes over as soon as the first one ends.

It looks for two and a half minutes, ends with exit code 2 and is tried again by itself; `install_service.py --status` explains the code. A guard that finds a Kazma no guard started tells you once an hour, not at every try. After an error in the guard's own code, crashes from long ago no longer delay the next start. On Linux, run `install_service.py --install` once: the unit file from before could stop trying after five refused starts.
