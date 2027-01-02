## Chat messages survive a second stop during recovery (2027-01-02)

**Chat** · If Kazma stops while answering a message sent during an outage, it tells you which message was interrupted and avoids running it twice. Messages still waiting are answered on restart.

Kazma tries to fetch Telegram, Slack and WhatsApp files again and asks you to resend files it cannot recover. It also retries the search for interrupted replies.
