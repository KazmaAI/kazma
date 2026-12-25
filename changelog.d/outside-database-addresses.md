## Keep a database password out of the answer (2026-12-25)

**Security** · A saved database address broken by its own password is refused before contact, and a driver's error never repeats a piece of it.

A password holding `@` and `/` ended the address early. Part of it was then named in the chat as a wrong port, or looked up as the host. For PostgreSQL an `@` alone did that, and a stray `%` or a space put the password in the log.

A table outside the allowed list is refused too when it shares its name with a subquery, stands in double brackets, or is a system view named like a quoted `WITH` part.

Tests run the outside reads for PostgreSQL, MySQL and MongoDB up to their drivers. They cover writes, logins that may write, limits, encryption and the data fence.
