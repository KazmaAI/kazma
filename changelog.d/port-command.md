## Setup can change an installed port (2026-12-28)

**Install** · `kazma setup port 9191` now changes the port saved during installation.

Run `kazma setup port` to see where the current port comes from. The guard checks the same port the server uses, even when the shell names another one.
