## Two guards no longer end each other's Kazma (2026-12-25)

**Install** · Only one guard at a time looks after Kazma: a second one leaves it alone, waits, and takes over as soon as the first one ends.

If the first one goes on, the second one gives up after at least two and a half minutes, ends with exit code 2 and is tried again by itself; `install_service.py --status` explains the code. If the first one hangs, you get a message that says which process to end. A guard that starts nothing tells you at most once an hour, not at every try. A guard's message about that, a crash, a stopped database or a wait for Docker is sent again when it certainly did not reach Telegram. After an error in the guard's own code, crashes from long ago no longer delay the next start.
