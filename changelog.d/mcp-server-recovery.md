## An MCP server that ended starts again by itself (2026-12-31)

**Developer** · When an MCP server's process ends or its connection breaks, Kazma starts it again, with a longer wait after each failure.

A server you stopped stays stopped, in every project folder. A new server that is switched on starts within half a minute. A tool call that was cut off is never repeated.
