## Memory off stores no chat turn by itself (2026-12-28)

**Memory** · While memory is off, Kazma stores no chat turn by itself and asks no model for facts.

The same holds while only `memory.auto_store` is off. A change of either switch counts from the next turn's end, also when another Kazma process made it. Work left from earlier turns waits and is tried again once memory is on. What you say while memory is off can still be added once it is on again. If the switches cannot be read, the last known answer counts. The results of swarm workers, lessons, weekly summaries and what you ask for by name go on as before.
