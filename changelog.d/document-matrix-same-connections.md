## The document failure matrix starts every run with the same connections (2026-12-24)

**Developer** · A check the connection pool makes on its own time is no longer planned as a step of a document operation.

With the second lock armed, each new space connection is checked in the pool's worker thread. A connection given back a moment late made the pool grow while the matrix recorded its steps, and the faults planned for that check never came. Each run now starts with a full pool. The check is failed in runs of its own that start with no connection, so every operation meets it each time.
