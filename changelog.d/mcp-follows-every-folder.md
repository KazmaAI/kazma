## An MCP server follows every change of the active folder (2026-12-30)

**Developer** · A server that works in the active folder, such as `git`, now starts in the new folder each time you change it.

Kazma keeps the server's settings with the placeholder for the folder, and gives it the folder only when it starts. A server that starts again after a failure takes the folder that is active at that moment.
