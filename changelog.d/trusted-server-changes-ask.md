## A trusted tool server asks before it changes something (2026-12-28)

**Security** · Marking an MCP server as trusted now covers its ordinary reads only.

An ordinary read is a tool whose name begins like one, such as `list_directory` or `get_issue`. A tool whose name holds a word of change, such as `write_file` or `list_archive`, one that names a key or a password, a database query and a name that doesn't say what the tool does need your approval, on a trusted server too. That also counts when approvals are turned off in Settings. The server chooses the names and no list of words knows every change, so mark only a server you trust. Tools that you put on the allowlist yourself, and approvals that you gave for a chat, count as before.
