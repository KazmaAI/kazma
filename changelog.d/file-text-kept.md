## Old text files keep their letters (2026-12-27)

**Chat** · Kazma's file tools, the web editor and the `filesystem` server no longer save over letters that they couldn't read.

An old Arabic Windows-1256 file, for example, was read with replacement signs and could be saved that way. Such a save now changes nothing and says what helps. In a chat it says so before you are asked to approve it. The `filesystem` server also can't edit such a file in place. Commands and scripts write files their own way, so this doesn't cover them.

On Windows, a new file made from a patch with Windows line endings no longer gets an empty line after every line.
