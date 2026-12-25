## The Docker move from PostgreSQL 16 to 18 finishes again (2026-12-25)

**Install** · `kazma setup postgres --upgrade` for the Docker database no longer stops with an error in its last step.

After the copy was restored, the step that takes rights away from other database
accounts started Docker in an old way and failed. The data in the old volume was
never touched. The test of the whole move ran in no job; it now runs every day.
