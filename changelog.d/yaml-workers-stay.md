## Swarm worker edits and removals survive restarts (2026-12-27)

**Swarm** · The Swarm page remembers edits and removals of workers from `kazma.yaml`.

If an older saved worker has the same name, the file wins. After you edit or replace that worker on the page, its saved settings count, its tool limits too. A lesson that Kazma learns by itself doesn't change that. If you rename it in the file then, both names appear.

A worker list that can't be read is no longer overwritten by the next change: Kazma reads it again first, keeps a copy of a damaged one beside it and names the copy in the log. If that isn't possible, the change is refused.
