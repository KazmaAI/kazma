## A planned fault that has ended no longer stops Kazma (2026-12-27)

**Developer** · With fault drills switched on, the first call after a timed fault ended waited for good, and "stop" never answered.

The clean-up of ended faults asked for a lock that it already held. This needs `KAZMA_CHAOS_ENABLED`, which is off by default.
