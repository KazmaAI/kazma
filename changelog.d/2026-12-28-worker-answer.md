## Swarm workers save time to write an answer (2026-12-28)

**Swarm** · A worker nearing its deadline stops starting tools and writes a partial answer from its findings.

Outside broadcasts, workers reserve the last fifth of active time, up to 30 seconds. An answer written in this reserve is marked partial even if it could have finished in time. A routing decision alone does not mark the answer. Failed or empty final calls follow normal failure rules, and schema validation can trigger a configured retry.
