## A failed deploy is undone without a worktree (2026-12-23)

**Install** · The deploy script's automatic revert works for merged pull requests and no longer competes with git's background maintenance.

`git fetch` starts background maintenance, which could remove the revert's half-made worktree entry, so the revert did not happen (CI, 22 December). `git revert` also refuses a range that holds a merge commit, and every pull request arrives as one. The revert is now one three-way merge built from git's objects, with no worktree or checkout. It keeps what `main` gained since, and a conflict stops it. The deploy's git commands start no maintenance, and the owner's page carries git's own error when a revert stops. It needs git 2.40 or later, which the script checks before a deploy starts. The undoing is one commit on `main`, built again when `main` moves meanwhile, and no pre-push hook applies to it.
