## Run selected jobs on main and scheduled builds (2026-12-22)

**Developer** · The Sonar job now runs on every CI event. Only its PR steps require pull request metadata.

All eight early jobs must succeed before deeper tests start. A skipped prerequisite blocks selection and fails the required summaries.
