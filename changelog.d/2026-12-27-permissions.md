## Unreadable permissions files block affected tools (2026-12-27)

**Security** · Kazma refuses affected calls when it cannot read kazma-permissions.yaml.

The error gives a line number when available and leaves out file contents.
After a repair, the next check retries without a restart.
