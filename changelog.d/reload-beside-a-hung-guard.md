## Reload waits for a slow guard and checks the lock before stopping Kazma (2026-12-27)

**Install** · After the operating system accepts a start request, the reload command never stops the server itself.

A newly acquired lock gives the guard its full startup time. A silent guard that keeps the lock is normally reported as hung after about 140 to 170 seconds. A systemd restart can stop Kazma too.
