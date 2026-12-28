## A move file is good only when it holds everything (2026-12-28)

**Install** · `kazma migrate export` ends with an error when the Postgres database, the document store or a data file is missing from the move file.

The message says which part is missing, where the unfinished file is, and to keep the old install. An earlier file of the same name stays as it is. For a database error the message carries a reference; the console shows the cause under it, without passwords. `verify` and `import` refuse an older file that lacks its Postgres database.
