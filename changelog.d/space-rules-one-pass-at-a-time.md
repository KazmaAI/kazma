## Two Kazma processes that start on one new Postgres database no longer trip over each other (2026-12-23)

**Spaces** · The rules that keep each space's rows apart are now put in place by one process at a time.

Both processes made the same database function, and one of them failed and started without the second lock. The function
and its rights are now made under the lock that every schema change takes. A restore and a database copy take it as well.
A process that cannot get its turn says so, and the next check puts the rules in place.
