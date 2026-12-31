## Four checks around skills, files and voice notes (2026-12-31)

**Security** · Kazma loads an installed skill only when its check has finished, and treats what a skill search finds as outside text.

A skill whose install record is damaged, or whose check ends with an error, isn't loaded; the list of skills says why, and `kazma agent-skills sign <folder>` writes a new record. A skill without a record still loads as unsigned. The names and descriptions of a skill search reach the model as outside text, one line each, and its answer may be at most 2 MB. Kazma's own MCP server uses its `--max-file-size` when it reads and searches files. On WhatsApp, Kazma asks whether the sender may use voice before it fetches the sound, as on Telegram.
