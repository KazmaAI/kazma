## An MCP server that ended starts again by itself (2026-12-31)

**Developer** · When an MCP server's process ends, Kazma starts it again, with a longer wait after each failure.

A server you stopped stays stopped, in every project folder. Every half a minute Kazma also starts a new or corrected server that is switched on. A running one restarts at once when you save it. Stop, Save and Kazma's own shutdown can interrupt a start, and they wait for no other server. A tool call that was cut off is never repeated.
