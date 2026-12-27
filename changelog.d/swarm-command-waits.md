## `/swarm` in a chat keeps its time while a card waits (2026-12-27)

**Swarm** · Waiting for an approval card no longer uses up the time of a `/swarm` task in the chat apps.

A task whose workers used up their time still ends, and the message names the time that was allowed. A broadcast waits 30 seconds longer than its workers, so the answers that are ready arrive when one worker runs out of time. An answer that is just being stored at the limit is no longer lost.
