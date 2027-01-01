## The document failure matrix is shared by both Postgres lanes in CI (2027-01-01)

**Developer** · The longest job of CI's Postgres tests hands a quarter of its work to the shorter one. Every case still runs, once.

- The matrix has four parts in CI: three in the documents lane, one in the stores lane beside its own tests. The files that change the server's roles run when that part has ended. A run without a lane keeps its three parts.
- Each lane checks its parts against the committed inventory: a case that is missing, skipped or in the wrong part fails the job.
- The parts are dealt by the seconds each case took in six runs, and start `pg_dump` and `pg_restore` themselves, not through Debian's script that looks for them.
