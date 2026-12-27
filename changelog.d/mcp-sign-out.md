## MCP sign-ins survive restarts (2026-12-27)

**Security** · A signed-in MCP server stays signed in after a restart, and a later sign-in or sign-out always counts.

Several uses at the same moment renew a sign-in once, and a renewed one is used only for the address it belongs to. Signing a server out through the API also ends a browser sign-in that is still open.
