## A patch set runs a project's tests only where the test runner may (2026-12-22)

**Spaces** · `file_apply_patch_set` asks the rule of `run_unit_tests` before it runs the tests beside the files it changed.

In a member's space, a shared project for anyone but the admin, and work bound to no space, the change is applied and the answer says the tests were not run. An install without Spaces is unchanged. A gate declares what keeps a member from each program that runs a project's code.
