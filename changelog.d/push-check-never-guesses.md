## The push check refuses what it cannot tell (2026-12-24)

**Developer** · A worktree whose own part failed on a commit can no longer push it on another worktree's passing report, and nothing the check cannot decide goes through.

- What the `pre-push` hook proves: a handoff passed for this very commit and base, in this worktree or another of the clone, and nothing this worktree ran on the same files is left failed or interrupted. A failed `--quick` run counts too, with all it ran.
- What it does not prove: that no other worktree saw a failure. Another worktree's failed browser or Linux part stops the push from there, not from here. The checks on GitHub decide.
- A failure is about the files it ran on. Another commit or branch in the same worktree is not held up by it, and one in a file git does not hold yet is not the commit's.
- A failure ends when the same part passes here on the same files with nothing left out. The part repeats what failed there by itself, so the command a refusal names always answers it. A handoff that passes here ends those of the parts it always runs. A run ends only what had failed before it was planned: a quick run that fails while a handoff is under way still stops the push. Every run is on record before it starts any work, so one that is killed, or cannot write how it ended, stops the push as well. A mark or a report that cannot be read refuses, with what to do. A mark's name says which process left it, so one that cannot be read is never taken for a run that is over, and no other run removes it while that process may still work.
- `--verify-report` gives the hook's answer, and also refuses uncommitted changes.
- A commit the destination already has needs no handoff. What was fetched from a remote shows that only for the address it was fetched from: with another push address, a rewritten one, several, or one two remotes share, the push needs a passing handoff like any other. That also holds for a commit of main pushed to a fork.
- Only a commit whose history never held the push check goes unchecked. Removing or renaming the check does not exempt a commit.
- The hook tries the checkout's own Python and then each one on `PATH`, and takes the first that runs. It runs nothing from the current folder or `PYTHONPATH`. It refuses, and says what to do, when no Python runs or no checkout has the check.
- Run `python scripts/prepush.py --install-hook` again where the hook is already installed.
