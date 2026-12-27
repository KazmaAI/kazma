## A spending limit stops a running swarm too (2026-12-27)

**Swarm** · Workers stop at the same cost limits as the chat and give back what they found.

Each worker asks the daily cost limit and the cost breaker before every model call, retries and backup models included. Its calls now count in the breaker. A chat task with its own cost limit keeps that limit, and its workers stop there. The answer names the limit, in the person's language. The limits and their defaults did not change.
