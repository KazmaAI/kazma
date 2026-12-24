## The push check refuses what it cannot tell (2026-12-24)

**Developer** · A part that failed on a commit in one worktree is no longer passed by another worktree's report, and nothing the check cannot decide goes through.

- A failed or interrupted part is remembered for the exact files it ran on, for the whole clone. A push of them waits until that part passes on them, in any worktree. Other commits are not held up.
- Each run keeps a record of its own. A pass answers only the failures that were there when it started and that it ran in full, a failed `--quick` run included.
- Only a commit whose history never held the push check goes unchecked. Removing or renaming the check does not exempt a commit.
- The hook tries the checkout's own Python and then each one on `PATH`, and takes the first that runs. It refuses, and says what to do, when none runs or no checkout has the check.
- Run `python scripts/prepush.py --install-hook` again where the hook is already installed.
