## The settings guide drops three settings that do nothing (2026-12-31)

**Developer** · The settings guide no longer lists `mcp.ide_server.enabled`, `mcp.ide_server.root` and `mcp.ide_server.max_file_size`, because Kazma doesn't read them.

The file server for an editor takes its folder and its read limit as options: `python -m kazma_gateway.mcp_server --root <folder> --max-file-size <bytes>`. An older `kazma.yaml` that still has these settings starts as before. The guide also says that `agent.rtl` changes no page: a page's direction follows its language.
