## Error messages and logs hide more private details (2026-12-27)

**Security** · Error messages hide private file paths, including network paths and quoted paths with spaces.

An unquoted Windows path with spaces can still show the part after the first space.
Logs keep only the host of Slack, Discord and Teams webhook addresses and hide signature values in other URLs.
