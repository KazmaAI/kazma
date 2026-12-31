## Concurrent memory benchmarks keep their paid answers (2026-12-31)

**Developer** · LongMemEval and the poisoning benchmark merge answers and verdicts under a file lock.

Unpublished answers stay in a recovery file. Replay checks both stores before replacing either one.
