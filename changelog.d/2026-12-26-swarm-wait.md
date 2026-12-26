## Approval waits pause the engine's dispatch timer (2026-12-26)

**Swarm** · The engine excludes approval waits from a single-worker dispatch's time budget.

The result reports `approval_wait_seconds`. The chat command `/swarm` has its own time limit.
