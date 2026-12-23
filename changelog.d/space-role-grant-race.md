## Two installs that start at once on one older Postgres server both get their space rules (2026-12-23)

**Spaces** · On PostgreSQL 15 and older, the second install no longer fails when both grant the space role together.

A role and its members belong to the whole server. PostgreSQL 16 and newer make the second grant wait. Older servers refuse
it, and that install started without its second lock. Kazma now reads the membership again and continues when it is there.
