## Windows uninstall keeps container data by default (2026-12-26)

**Install** · The uninstall plan explains why it keeps the engine when a data volume exists or the engine does not answer.

To delete the engine and its data, run `kazma setup engine --remove` before
uninstalling. If the engine's WSL distro is confirmed absent, Kazma cleans up
the remaining components. The `--remove-data` plan warns that removing the
engine deletes every container, image and volume in it.
