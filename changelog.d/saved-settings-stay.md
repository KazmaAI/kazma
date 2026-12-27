## Microsoft sign-in and swarm edits survive restarts (2026-12-27)

**Web UI** · What you save for Microsoft sign-in and for swarm workers now stays after a restart.

Settings remembers the Microsoft organization you typed. If you typed one before this update, type it once more. Edits, tool lists and removals of workers from kazma.yaml survive a restart, and untouched workers still follow the file. A worker file that can't be read no longer stops the swarm. When an environment variable sets the organization or the number of backups, the field is closed and says so. If the settings can't be read, no old backup is deleted.
