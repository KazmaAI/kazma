## One time limit for each MCP call over HTTP (2027-01-02)

**Chat** · A connected MCP server can no longer keep a call open by sending a trickle of bytes or event comments.

The server's time limit covers the wait for a previous call and the entire reply.
If the server stays busy, Kazma says that nothing was sent. If a tool could have
made a change before its reply timed out, Kazma reports the outcome as unknown
and does not repeat the call. The next call can use the same session.

Both HTTP transports use the same reply size limit as stdio, 16 MiB by default.
Kazma stops reading as soon as a reply exceeds that limit.
