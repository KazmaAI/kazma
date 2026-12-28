## A stopped push with submodules says that part of it may have arrived (2026-12-28)

**Developer** · When `git push` also pushes submodules and one of them fails, Kazma always says that the outcome is uncertain.

Git pushes the submodules first, so one can have arrived before the next failed. Before, the answer hung on a last line of git's that sometimes comes too late to be read.
