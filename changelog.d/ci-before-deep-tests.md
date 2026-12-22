## Fast checks run before database and browser jobs (2026-12-22)

**Developer** · GitHub waits for the submission checks before allocating deep test runners.

The required aggregate checks fail if a prerequisite fails or goes missing. A read-only report groups failures by commit and calls for an independent diagnosis after two failed repairs.
