## The handoff takes only a git ref as its base (2026-12-24)

**Developer** · `scripts/prepush.py --base` refuses a value git could read as an option, a range or an address, before git runs.

The branch it asks the remote about is the one git itself says the base follows. A local branch named like a remote's is no longer taken for it.
