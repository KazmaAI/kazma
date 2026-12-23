## A cancelled CI run starts fewer jobs and still never passes (2026-12-23)

**Developer** · A run replaced by a new push no longer starts its test selection.

The three required summaries still run and fail, because GitHub counts a required check that was skipped as passed. The branch protection guide now also states the merge queue's limit of two builds at once.
