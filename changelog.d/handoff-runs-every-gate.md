## A passed local check means the rule checks pass on GitHub too (2026-12-23)

**Developer** · The check before a push runs every rule check GitHub runs, and a push without a passed one is refused.

- `python scripts/prepush.py` runs every test function that reads the source, a register or a changed file, whether anyone has measured it or not, with the mandatory test files, Bandit and the README checks. GitHub runs the rest of those files. One runs at a time, and it says how many minutes it needs at the pace it measures.
- `python scripts/prepush.py --quick` is the check for the edit loop. It runs beside anything and never clears a push.
- A test that reads the checkout under any name, or through a helper, a fixture or a script, counts as a rule check. GitHub left such tests out of an affected plan too.
- A changed product file that no test names, such as a word catalog, a prompt or a skill manifest, runs the full suite. A README or a licence does not.
- Each run says which changed file added which check.
- A `pre-push` hook refuses every branch of a push whose commit no handoff has passed. Install it once in each clone with `python scripts/prepush.py --install-hook`.
