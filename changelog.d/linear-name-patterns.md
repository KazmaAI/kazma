## Long unbroken text is read faster (2026-12-27)

**Developer** · Four patterns that look for file names and addresses take time in step with the text's length.

A run of thousands of letters and dots without a space could hold a turn for seconds. The sweep over
all patterns now tries such a run too, so a new slow pattern is named.
