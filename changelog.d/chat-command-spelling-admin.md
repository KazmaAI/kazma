## A guest cannot run an admin's chat command by spelling it differently (2026-12-25)

**Security** · In a chat app, `/swarm-x`, `/ide!` or `/report@name` no longer runs a command only the admin may send.

Spelled that way, a guest could send the swarm's results to another group, change the project folder, or delete a
Knowledge library. A guest's `/skill install` is now refused at once; it started a model turn first.
