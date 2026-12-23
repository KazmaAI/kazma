## An armed Postgres test process starts only on a prepared server (2026-12-23)

**Developer** · The matrix's processes check that the server's space role exists before they arm their databases.

The role belongs to the whole server. It was made once before the three processes started, and nothing but that order kept
them from making it beside each other. Each process now reads the role from the server and refuses to start without it.
