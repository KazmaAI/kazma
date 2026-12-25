## The document failure matrix no longer runs Windows short of ports (2026-12-24)

**Developer** · A Postgres case of the matrix no longer fails because Windows found no free local port.

Windows keeps the port of a closed connection for two minutes. The matrix left more than 5,000 waiting, and a connection was then refused now and again with `Address already in use`, in a different case each run. Connections made under the matrix now give their port back when they close. A case whose planned failure never came also says what stopped it.
