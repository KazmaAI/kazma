## Two guards no longer end each other's Kazma (2026-12-25)

**Install** · A second guard leaves Kazma alone while the first one is at work, also while that one waits for a stuck Kazma to stop, and takes over as soon as the first one ends.

It looks for two and a half minutes, ends with exit code 2 and is tried again by itself; `install_service.py --status` explains the code. A guard that finds a Kazma no guard started tells you once an hour, not at every try, and tries again when the message could not be sent; so do its messages about a crash, a database that is down and a Kazma that waits for Docker. A PC that slept no longer lets a second guard end a healthy Kazma. After an error in the guard's own code, crashes from long ago no longer delay the next start.
