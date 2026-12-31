## A saved MCP server runs with its new settings at once (2026-12-31)

**Developer** · Saving a running MCP server restarts it. When a server over HTTP restarted and answers that it doesn't know the session, Kazma connects to it again.

A server that is down, and that you didn't stop, starts with its new settings within half a minute after you save them. A broken SSE connection is tried again about every minute, once the calls that still run on it are done. A call is never sent a second time, and a slow answer leaves the server connected. A server you stop or save while Kazma moves to another project folder, or while Kazma starts, stays as you left it. A server you save while it is starting runs with its new settings. When the agent tests a server for you, the test's process ends with the test.
