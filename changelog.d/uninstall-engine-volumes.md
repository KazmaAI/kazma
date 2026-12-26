## Windows uninstall keeps container data by default (2026-12-26)

**Install** · The uninstall plan explains why it keeps the engine when a data volume exists or the engine does not answer.

If the engine's WSL distro is already gone, Kazma cleans up the remaining
components. A container outside the setup services, such as `kazma-db`, with
a volume blocks `kazma setup engine --remove` unless you use `--force`.
