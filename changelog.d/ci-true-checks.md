## Repository checks name the actual fault, once (2026-12-23)

**Developer** · A failing rule check says what the change added, where, and the one fix.

- The debt ratchet compares a change with its merge base and names the entries the change added. It used to print the last three by file name. A count that falls passes, and `python tests/_debt_scan.py --lower` lowers the stored limits in `tests/debt_limits.json`, which can never rise. The scan takes about 16 seconds instead of 112 on the same computer.
- The space-scope check follows what a name holds by the syntax tree. A dict that shares a name with a scope variable no longer fails it, and it now also reads scopes given by a `with` block or an annotated parameter.
- Each JavaScript test file has one runner, `tests/test_js_suites.py`. A second runner of the folder and fourteen Python tests that ran one file each are gone, so one fault is reported once. A file that never ends is named after 90 seconds, and a missing Node fails in CI.
- The side menu's intended order has one copy for the tests, `tests/_menu_order.py`. A changed menu fails one test, which says what moved and where to record the decision.
- Settings → Packages lists the core packages and each extra's packages as this build declares them in `pyproject.toml`. The page's own lists had fallen behind: Development lacked pytest-timeout, and Memory & RAG lacked PyTorch. An extra with a declared package missing now reads partial.
- The list of validated settings holds the stored names and why each is checked. It says what to add for a new rule, and it fails when a rule goes or a stored name changes.
- Tests that read a page script's text find a function by its name alone, through `tests/_js_source.py`. A new parameter no longer fails tests that are not about it. The locator agrees with Node's parser on all 1,680 functions of the page scripts, and a new cut by signature is refused.
- Twenty-five rule checks now say which file and line broke the rule, and what to change. A new kind of chat-app button fails one test instead of two, and only where an adapter leaves it out. Each message was read once on a planted fault.
- The check that every state of running work is mapped now reads the states of a council, a chat's task and the memory tidy-up where they are defined. It had compared those three mappings with themselves.
