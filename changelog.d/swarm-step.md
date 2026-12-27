## Swarm steps keep findings when time runs out (2026-12-27)

**Swarm** · A timed-out step keeps the worker’s partial findings and counts its tokens and cost.

If one worker handed the step to another, the partial result includes replies from both. A step that ran a tool that changes things stays unsafe to retry.
