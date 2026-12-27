## Long unbroken text is read faster (2026-12-27)

**Developer** · Three patterns that look for file names and addresses take time in step with the text's length.

A run of thousands of letters and separators without a space could hold a turn for seconds. The sweep over
the patterns now tries such runs too.
