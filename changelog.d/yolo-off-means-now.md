## Switching YOLO off ends every open window (2026-12-31)

**Security** · `KAZMA_ALLOW_YOLO=0` ends YOLO in every chat, a window with no end time included.

Danger tools ask for approval again from the restart that reads the setting. The same holds in production without `KAZMA_ALLOW_YOLO=1`. A window that ended this way stays ended when YOLO is allowed again, and the log and the daily report show when it ended. An approval you gave for one tool keeps its own end time.
