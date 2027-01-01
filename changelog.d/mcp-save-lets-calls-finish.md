## A save lets running MCP calls finish (2027-01-01)

**Developer** · Saving an MCP server lets every process finish the call it is answering, up to that call's time limit, also in other task folders.

New calls use the new settings. A call that still waited for its turn isn't sent, and Kazma says so. Stop, removal and shutdown end the old processes too. A call whose server is just starting in the task's own folder goes on when you change the project folder. While Kazma stops, a server that already runs in a task's folder still answers the work that is being finished.
