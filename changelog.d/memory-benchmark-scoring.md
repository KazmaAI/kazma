## Memory tests count missing facts and check the order of displayed answers (2026-12-31)

**Memory** · The benchmark counts questions about lost facts, checks whether an earlier value appears first in the text shown to the model, and says which share of the found facts has a listed name.

- `named_found` counts a name only when the same fact also has the right value. It is locked beside `named`, which stays as it was.
- An undated meeting must be stored as an event.
- A new recording is compared with the last one's spread when both answer the same questions. A larger drop is locked only with `--accept-lower "why"`.
