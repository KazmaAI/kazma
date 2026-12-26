## Windows uninstall keeps container data by default (2026-12-26)

**Install** · The uninstall plan explains why it keeps the engine when a data volume exists or the engine does not answer.

To delete the engine and its data, run `kazma setup engine --remove` before
uninstalling. A container outside the setup services, such as `kazma-db`, with
a volume blocks that command unless you add `--force`. If Windows no longer
has the engine's WSL distro registered, Kazma cleans up the remaining
components. The `--remove-data` plan warns that removing the engine deletes
every container, image and volume in it.
