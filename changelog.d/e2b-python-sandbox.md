## Python stays in a sandbox when Kazma selects E2B (2026-12-31)

**Security** · The approval card explains when Kazma can try Docker after E2B.

Kazma tries Docker only if it is enabled and available and the code has
not started in E2B. If the outcome is unknown, Kazma stops without repeating the run.
