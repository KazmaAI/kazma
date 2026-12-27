## Calendar searches follow local time (2026-12-27)

**Chat** · Google Calendar and Outlook searches use your configured time zone when you leave out the offset.

A date covers the full local day, even when the clocks change. A search with a start and no end covers seven days from that start. If an event begins in an hour that the clocks skip, Kazma asks for a valid time before contacting the calendar.

For offsite backups, rclone and restic start with a cleaned environment that keeps what the remote signs in with. If yours needs another secret variable, name it in `KAZMA_CHILD_ENV_ALLOW`.
