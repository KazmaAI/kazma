## The settings guide drops unused keys and the guard remembers each page (2026-12-31)

**Developer** · The shipped settings and guide now omit unused storage options, and the local example shows how to configure voice and the server address.

Older files with `storage.engine`, `storage.path` and `storage.vector_dim` still work. Backups can still restore custom values. The agent still reads `storage.checkpoint_path`.

The guide also drops `mcp.ide_server.enabled`, `mcp.ide_server.root` and `mcp.ide_server.max_file_size`. Set the editor file server's folder and read limit with `python -m kazma_gateway.mcp_server --root <folder> --max-file-size <bytes>`. Page direction follows the language regardless of `agent.rtl`.

The guard tracks each page's 15-minute cooldown separately. If it cannot read the container dependency record, it logs the problem and waits before attempting repairs.
