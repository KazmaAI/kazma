## Swarm workers are kept as they were set (2026-12-25)

**Swarm** · A worker keeps its tool limits, its new role and its edits after a restart.

A worker limited to some tools had every tool from the next start on, and a new role or prompt waited for that start.
A worker, an edit, a removal or a template that could not be written is now said and not made; it was called saved.
Editing a worker made from a template also changed the template and its other workers.

The limits of a worker added before this update were never written: choose its tools again (remove it, and add it
with its tools). A worker named in `kazma.yaml` is still taken from that file at each start, not from the page.
