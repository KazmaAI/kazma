## Chat switches models sooner after a rate limit (2027-01-02)

**Chat** · When a backup is ready and you can use it, Kazma waits at most once for up to 10 seconds before retrying a rate-limited model.

If the retry hits the same limit, chat and workers try the backup. Keepalives can still keep a queued request open. Once output starts, Kazma treats the reply as cut off if a full read timeout passes without more text, reasoning or tool call data.
