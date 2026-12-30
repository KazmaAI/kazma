## Space moves preserve text and legacy facts keep their space (2026-12-30)

**Spaces** · Moving a space now changes identities only in the fields that record them.

Code, messages and file names beginning with `member_` keep their wording.
Converting memory from the first memory system keeps each space's facts in
that space. Rows that name no space go to the owner's, and the result counts
them. A row with a space name that can't be used stays in the old file, and
the result lists it.
