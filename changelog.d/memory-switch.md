## Memory off stores no chat turn (2026-12-27)

**Memory** · While memory is off, Kazma stores no chat turn by itself, and what was said then is not added later.

The time when something was said decides: a turn stays out when memory was off as you asked, as you added words to it, or as its answer ended. A question you asked while memory was on is kept alone when its turn then failed. The same holds while only `memory.auto_store` is off; what you ask Kazma to remember is then still stored. Kazma keeps the times when memory was off, nothing of what was said. Work left from earlier turns waits while memory is off. The chats themselves stay as they are.
