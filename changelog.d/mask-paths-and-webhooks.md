## Error messages and logs hide more private details (2026-12-27)

**Security** · Error messages hide every private file path, and logs hide webhook addresses.

A path in an error message is hidden wherever the folder lies, also a network path and a quoted path with spaces. API routes, web addresses and chat commands stay readable. Of a Slack, Discord or Teams webhook address only the host is kept, because the rest is its password.
