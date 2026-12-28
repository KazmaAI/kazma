## Each message of a chat keeps its own time (2026-12-28)

**Chat apps** · In the web page's copy of a chat app's chat, each message keeps the time it came and each answer stays with its own question, also when the same words are sent several times.

A question sent again after a failed turn is a message of its own. Words added while a turn runs keep the time they were said, also in a fork and after a restore, and a fork keeps the times of its answers. No model is sent these times.
