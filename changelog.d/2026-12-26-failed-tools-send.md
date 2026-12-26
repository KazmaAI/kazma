## Failed sends, package installs and status checks are recorded as errors (2026-12-26)

**Chat** · Kazma records failures from messaging, package installation, system health checks and X status.

A rejected send can be corrected. When an installer exits with an error, the agent can continue with the exit code and a redacted excerpt of the output. If delivery is uncertain or an installer was interrupted, Kazma stops the turn to avoid repeating the action.
