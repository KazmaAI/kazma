## A backup or restore never uses another install's database container (2026-12-23)

**Install** · Kazma checks that a Docker container runs its own database before it uses the PostgreSQL tools inside it.

On a machine without `pg_dump`, Kazma runs the tools inside the container that `KAZMA_DB_CONTAINER` names, or `kazma-db`.
Nothing checked that this container held the database in `KAZMA_DATABASE_URL`. With two installs on one machine, a backup
could copy the other install's data, and a restore could replace it. Kazma now compares the two servers first and stops
with a clear message when they differ. Set `KAZMA_DB_CONTAINER=-` to use no container at all.
