## The shipped settings hold only what Kazma reads, and the guard times each page by itself (2026-12-31)

**Developer** · The shipped settings and guide now omit unused storage options, and the local example shows how to configure voice and the server address.

An older file or backup with `storage.engine`, `storage.path` and `storage.vector_dim` still loads: at a start Kazma removes the old default values and keeps your own, and uses neither. It reads `storage.checkpoint_path`. In `kazma.local.yaml`, `KAZMA_PORT`, `KAZMA_HOST` and the top-level `voice` block take the place of `ui.port`, `ui.host` and `gateway.voice`, which Kazma doesn't read.

The guide also drops `mcp.ide_server.enabled`, `mcp.ide_server.root` and `mcp.ide_server.max_file_size`. Set the editor file server's folder and read limit with `python -m kazma_gateway.mcp_server --root <folder> --max-file-size <bytes>`. Page direction follows the language regardless of `agent.rtl`.

The guard tracks each page's 15-minute cooldown separately. If it cannot read the container dependency record, it logs the problem and waits before attempting repairs.
