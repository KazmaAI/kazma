## An MCP server that ended starts again by itself (2026-12-31)

**Developer** · When an MCP server's process ends, Kazma starts it again, with a longer wait after each failure.

A server you stopped stays stopped, in every project folder. Every half a minute Kazma also starts a new server that is switched on. When you change the project folder, or a server starts again, its calls in other folders go on. Stop and Kazma's own shutdown can interrupt a start, and they wait for no other server. A tool call that was cut off is never repeated.
