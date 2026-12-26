## The terminal editor changes only what was typed (2026-12-25)

**Developer** · A file the terminal editor cannot give back as it was opens to read, and is not changed.

A form feed or U+2028 became a line end when such a file was saved, and mixed line ends became all the same. A file that
another program holds is not called changed, the letters typed in a locked file stay in the editor, and the refusal of
an old encoding is in the language of the terminal.
