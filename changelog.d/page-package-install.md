## Package installs see no keys and always end (2026-12-25)

**Security** · Installing a package from Settings or a chat alert no longer hands Kazma's keys to the package's build scripts.

The install programs ran with the server's whole environment, the vault key among it. A private index or proxy with a password must now be named in `KAZMA_CHILD_ENV_ALLOW`.
An install that hangs is stopped after an hour, with every program it started, and says so. Before, the button did nothing more until Kazma restarted.
An install that has nothing to do with memory no longer changes memory's status, and one that a restart broke off no longer keeps the Memory page's install button off.
