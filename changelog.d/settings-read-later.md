## Kazma retries settings that were unavailable at startup (2026-12-31)

**Install** · Kazma picks up saved logging settings once the store answers and keeps the current container engine during an outage.

The agent retries a failed identity read when it builds its prompt. If the recovery notes file is busy, Kazma keeps changes in memory and merges them when it can read the file again.
