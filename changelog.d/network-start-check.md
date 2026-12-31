## Kazma checks the sign-in secret before a network start (2026-12-31)

**Security** · Kazma refuses easy-to-guess secrets on network addresses and behind declared proxies.

The startup message names the file to edit and gives a command to generate 32 random characters. Updates check the secret before stopping a running server.
