## The main Docker image builds again (2026-12-27)

**Install** · `docker compose up -d --build` failed since 22 December, and works again.

The lock leaves out one package that Kazma answers with another (orjson, by meteorjson), and pip looked for it while the image was built.
The images now install exactly what the lock names.
