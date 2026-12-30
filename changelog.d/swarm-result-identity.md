## Each swarm result has its own memory (2026-12-30)

**Swarm** · Kazma remembers each worker result once, even when a task replays.

Separate tasks and pipeline steps keep their own memories even when their answers match.
