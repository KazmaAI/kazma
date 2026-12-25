## Browser tests wait for what the screen shows (2026-12-23)

**Developer** · Every browser test waits for the state it asserts, and watches what must not appear for a short time.

A page draws a moment after its data changes, so a check made at once passed on an idle machine and failed on a loaded one. A new gate refuses such a check, also when the value was stored in a name or returned by a helper first.
