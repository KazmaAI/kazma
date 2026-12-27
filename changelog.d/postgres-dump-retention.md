## Postgres backups respect the configured count and folder (2026-12-27)

**Install** · Local Postgres backups keep the requested number of valid dumps and report the newest one in the configured backup folder.

The default is three dumps. Invalid counts trigger a warning and keep three dumps. KAZMA_PG_BACKUP_RETENTION overrides backups.pg.retention.
