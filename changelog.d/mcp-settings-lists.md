## A damaged list of MCP servers is marked, not shown (2026-12-31)

**Security** · When the saved list of MCP servers can't be read, the settings, a backup, an export and the log say "unreadable" instead of its text.

- A backup made then names the lists it left out. Restoring a good backup replaces the damaged list and keeps the servers' sign-ins.
- A damaged list inside a backup is refused by name, and the other settings are restored. A server whose key is hidden in the backup comes back without the key, and Kazma asks for it.
- The clean-up of sign-ins also counts the servers in `kazma.local.yaml`.
- When `kazma.yaml` or `kazma.local.yaml` can't be read, the log names the line.
