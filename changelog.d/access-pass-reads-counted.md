## Cloudflare key-read tests count reads, not a race (2026-12-23)

**Developer** · The Access pass tests wait for every key read that was begun, and hold the read instead of timing a request.

A key read starts on its own thread, so a count taken at once could miss it (`assert 1 == 2` in CI on 22 December). The stand-in now answers how often it was asked only when every read begun has asked. "Nobody waits for Cloudflare" is shown by an answer that arrives while the read is still held; the old 1 s and 2 s stopwatch limits are gone.
