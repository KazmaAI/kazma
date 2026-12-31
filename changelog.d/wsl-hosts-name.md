## The fixed WSL address changes only its own name in Windows' hosts file (2026-12-31)

**Install** · The script for a fixed WSL address leaves every other name, comment and line of the hosts file as it is.

Before its first change it keeps a copy as `hosts.kazma-backup`. It shows the
address `http://kazma.wsl:9090/` only when the file holds the name.
