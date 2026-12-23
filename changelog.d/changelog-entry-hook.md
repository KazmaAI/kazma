## A badly written changelog entry stops at the commit (2026-12-23)

**Developer** · A commit hook reads each pending changelog entry and names the line that is wrong.

The hook, the check before a push and the pull request's check use one validator and give one answer, whether an entry is committed, staged or still being edited. The hook also refuses a change to an entry that is already on main.
