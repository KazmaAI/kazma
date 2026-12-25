## Browser tests measure a page at rest (2026-12-23)

**Developer** · A browser test reads the page by script only after what it just did is drawn.

Layouts are measured once nothing moves, and what must not change is watched for a while. Fixed pauses in the menu, chat window, language and session tests are gone.
