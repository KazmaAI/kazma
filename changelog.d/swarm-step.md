## Swarm steps keep findings when time runs out (2026-12-27)

**Swarm** · A timed-out step keeps partial replies, each worker’s name above its own when the step doesn’t show it, and counts the recorded tokens and cost.

Workers can still retry or use a backup within the step’s time limit. This covers pipelines, conditional routes, fan-out, consultations and broadcasts. Recent results prefer a finished worker answer over a partial one when there is no combined answer.

Cancellation and watchdog stops are unchanged.
