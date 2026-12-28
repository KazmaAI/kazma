## Memory off stores no chat turn by itself (2026-12-28)

**Memory** · While memory is off, Kazma stores no chat turn by itself and asks no model for facts.

The same holds while only `memory.auto_store` is off. A change of either switch counts from the next turn's end, also when another Kazma process made it. Work left from earlier turns waits and is tried again once memory is on, also when its chat moves to another space meanwhile. What you say while memory is off can still be added once it is on again.
