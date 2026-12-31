## An MCP server that restarted is connected again (2026-12-31)

**Developer** · When the connection to an MCP server over HTTP breaks, or the server restarted and no longer knows Kazma, Kazma connects to it again.

The call that met it is never sent a second time, and a slow answer leaves the server connected. A server you stop or save while Kazma moves to another project folder, or while Kazma starts, stays as you left it. A server you save while it is starting runs with its new settings. When the agent tests a server for you, the test's process ends with the test.
