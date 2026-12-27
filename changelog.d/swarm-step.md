## Swarm steps keep findings when time runs out (2026-12-27)

**Swarm** · A timed-out step keeps partial replies under each worker’s name and counts the recorded tokens and cost.

Workers can still retry or use a backup within the step’s time limit. This covers pipelines, conditional routes, fan-out, consultations and broadcasts. Recent results prefer a finished worker answer over a partial one when there is no combined answer.

Cancellation, watchdog stops and chat delivery are unchanged.
