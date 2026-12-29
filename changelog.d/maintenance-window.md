## Maintenance waits for chats, reminders and scheduled tasks (2026-12-28)

**Install** · `kazma maintenance begin` waits up to 15 minutes until no chat turn, reminder or scheduled task runs before stopping Kazma.

Press Ctrl+C to stop waiting and see whether a pause is active. If Kazma stays busy, the command leaves it alone. If the stop fails, the pause remains. Without a guard, start Kazma by hand after updates. After maintenance, Kazma has 15 minutes to become healthy before the owner is alerted.
