## Repository checks name the actual fault, once (2026-12-23)

**Developer** · A failing rule check says what the change added, where, and the one fix.

- The debt ratchet compares a change with its merge base and names the entries the change added. It used to print the last three by file name. A count that falls passes, and `python tests/_debt_scan.py --lower` lowers the stored limits in `tests/debt_limits.json`, which can never rise. The scan takes about 16 seconds instead of 112 on the same computer.
- The space-scope check follows what a name holds by the syntax tree. A dict that shares a name with a scope variable no longer fails it, and it now also reads scopes given by a `with` block or an annotated parameter.
