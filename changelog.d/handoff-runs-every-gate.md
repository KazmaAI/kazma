## A passed local check means the rule checks pass on GitHub too (2026-12-23)

**Developer** · The check before a push runs every rule check GitHub runs, and a push without a passed one is refused.

- `python scripts/prepush.py` runs every source and register gate, whether anyone has measured it or how long it takes, with every test that names a changed file, Bandit and the README checks. It takes minutes, so one runs at a time.
- `python scripts/prepush.py --quick` is the check for the edit loop. It runs beside anything and never clears a push.
- A test that walks the checkout under any name, or through another test's helper, counts as a gate. GitHub left such tests out of an affected plan too.
- A changed product file that no test names, such as a word catalog, a prompt or a skill manifest, runs the full suite. A README or a licence does not.
- Each run says which changed file added which check.
- The `pre-push` hook refuses a branch whose commit no handoff has passed. Run `python -m pre_commit install` once more in each clone.
