## Deployment checks the whole test chat reply (2026-12-30)

**Developer** · The test chat after an update passes only when the model answers OK, in English or Arabic.

A wrong answer gets one more chat. An answer with more words around an English OK passes with a warning.
The check registers each chat before it keeps it out of memory. Since 9 December the server refused this for a chat it did not know, and the test chats stayed in memory.
If the server can't delete a test chat, a warning names the chat. That alone doesn't take the update back.
