## An MCP server keeps no folder of an earlier change (2026-12-30)

**Developer** · A server that works in the active folder, such as `git`, gets that folder only when it starts, and its settings keep the placeholder.

A server that starts again after a failure takes the folder that is active at that moment. A server started for work in another folder is made from the same settings, so it never works in the folder of an earlier change.
