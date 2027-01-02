## Chat messages survive a second stop during recovery (2027-01-02)

**Chat** · Kazma keeps messages until the chat handler finishes and retries refused notices on the next message.

Kazma tries to fetch Telegram, Slack and WhatsApp files again and asks you to resend files it cannot recover. It also retries the search for interrupted replies.
