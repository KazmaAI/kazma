## The editor's work for the swarm reaches a worker (2026-12-25)

**Developer** · "Send to swarm" and the coding skills of the editor now run a worker, which uses your model, and work that failed is said to have failed.

The editor named no worker, so every task ended at once with "requires at least one worker", and the page, the chat
command and the terminal said it was sent. The swarm now chooses the worker. The page's buttons keep the rules of the
Swarm page, where only the admin starts work, and `/ide` in a chat keeps those of `/swarm`. A skill on a file that is outside the
folder, is not there or has a line break in its name is refused before a worker runs. A failure is shown without keys and paths.
