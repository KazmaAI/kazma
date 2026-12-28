## Memory off stores no chat turn by itself (2026-12-28)

**Memory** · While memory is off, Kazma stores no chat turn by itself and asks no model for facts.

The same holds while only `memory.auto_store` is off. For what is stored, a change of either switch counts from the next turn's end, also when another Kazma process made it. Work left from earlier turns waits: it is tried again every 15 minutes, and goes on once memory is on. What you say while memory is off can still be added once it is on again. If the switches cannot be read, the last known answer counts. A chat that moves to a shared space while memory is off brings no missed turn into memory; if the switches cannot be read, its missed turns wait until they can. What you asked Kazma to forget or to leave out of memory holds at all times. The results of swarm workers, lessons, weekly summaries and what you ask for by name go on as before.
