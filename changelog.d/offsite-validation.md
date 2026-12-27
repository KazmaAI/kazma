## Backups report an unusable offsite destination (2026-12-27)

**Install** · A backup whose copy to another place cannot be made now raises an alert and says why.

Before, a copy to a destination Kazma does not know, or through a missing rclone program, was left out without a word. Settings, a settings restore and a YAML import refuse an unknown destination. One that was saved earlier stays as it is, and each backup reports it as a failed copy.
