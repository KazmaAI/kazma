## A file change that failed is no longer called done (2026-12-25)

**Web UI** · Deleting a file that another program holds open is shown as failed in the editor and in chats.

The same holds for text that could not be added to a file, and for a file that could not be shared or sent.
What is refused before anything was written (a folder, a read-only file, a character the encoding does not have, a
content that is no text) does not stop the chat; a failure in the middle of the writing still does.
