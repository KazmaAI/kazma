## A saved MCP server runs with its new settings at once (2027-01-01)

**Developer** · Saving a running MCP server restarts it. When a server over HTTP restarted and answers 404 for the old session, Kazma connects to it again.

Save lets a process finish the call it is answering, up to that call's time limit. This includes processes in other task folders. New calls use the new settings. Stop, removal and shutdown end the old processes too.

A server that is down, and that you didn't stop, starts with its new settings within half a minute after you save them. A broken SSE connection is tried again about every minute, once the calls that still run on it are done. A call is never sent a second time, and a slow answer leaves the server connected. A server you stop or save while Kazma moves to another project folder, or while Kazma starts, stays as you left it. A server you save while it is starting runs with its new settings. When the agent tests a server for you, the test's process ends with the test. A call whose server is just starting in the task's own folder goes on when you change the project folder. While Kazma stops, a server that already runs in a task's folder still answers the work that is being finished.
