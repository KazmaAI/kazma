## Browser checks that can fail (2026-12-23)

**Developer** · Every check of a browser test now runs and can fail.

The voice button, the plan card's running step and the place of a finished answer were checked only when the page happened to show them. The tests now bring the page to that state first, and a gate refuses a check the page can skip.
