## Five small places (2026-12-31)

**Developer** · Kazma lists your chats faster, writes no `.kazma` folder where it was started, reads and writes a file in the encoding it is given, names the close button of a notice for screen readers, and logs when it drops an old database address.

- Whether a chat is kept out of memory is asked on one connection for the whole list (two for each chat before: 600 for 300 chats). A chat you keep out stays hidden.
- When the install's own folder can't be found out, the list of installed parts stays in the settings and a stall report with the server's main stack goes to the log.
- An encoding that isn't one for text files, or one that can't hold the text, is refused before anything is written. Written with its own encoding, a UTF-16 file keeps its line endings.
