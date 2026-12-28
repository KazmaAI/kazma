## Swarm pipelines keep their numbered steps (2026-12-28)

**Swarm** · Run and Retry check every worker before the first step starts.

New steps ask you to choose a worker. Use `auto` only on its own. Retry also accepts registered on-demand templates. Missing or switched-off workers stop the whole pipeline so later steps keep their numbers and approval stops.
