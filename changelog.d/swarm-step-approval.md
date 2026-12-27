## Swarm steps keep their work time during approval (2026-12-27)

**Swarm** · Waiting for an approval card pauses the step that requested it.

This applies to new and resumed pipelines, conditional routes, fan-out and consultations. Workers that run beside it keep their own time limits.

The task watchdog and Temporal work budget also exclude approval waits. Broadcast workers,
the chat apps' `/swarm` command and approval cards keep their own time limits.
