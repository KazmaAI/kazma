## MCP sign-ins survive restarts (2026-12-27)

**Security** · Kazma keeps a shared MCP sign-in until the last server using it is removed, and a late reply cannot replace a newer sign-in.

The MCP and Settings pages warn if cleanup fails. Clearing the sign-in through the API also ends a pending browser login.
