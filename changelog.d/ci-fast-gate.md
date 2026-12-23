## Database and browser jobs start within a minute again (2026-12-23)

**Developer** · GitHub waits only for the four checks that end within a minute before it starts the deep tests.

Compile, Lint, JavaScript syntax and the shipped wheel still withhold the deep tests when one is red. Fresh imports, the security scan, README metrics and SonarCloud now run beside them. Waiting for those four held every deep job back 282 to 400 seconds.

A red or missing result of any of the eight still blocks a merge. The required `Tests` check now reads SonarCloud's result as well as README metrics.
