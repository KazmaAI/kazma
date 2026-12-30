## Deployment checks the whole test chat reply (2026-12-30)

**Developer** · The test chat after an update passes only when the model really says OK, in English or Arabic.

A wrong answer gets one more chat. An answer with more words around the OK passes with a warning.
The check registers each chat before it keeps it out of memory and says when an older server can't do that.
If deletion fails twice, a warning names the chat without triggering a rollback.
