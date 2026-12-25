## The terminal editor keeps what was typed (2026-12-25)

**Developer** · A save that was refused is no longer taken for a save, and a file is not emptied or spoiled by one.

Closing or quitting with text that is not saved asks first. A file that changed on disk after it was opened is
replaced only on a second Save, and one that is not UTF-8 text is not written over, on the web page either.
Ctrl+D does what its button says, lines with square brackets are shown whole, and the preview reads Arabic.
A new file with Windows line ends no longer gets an empty line after every line.
