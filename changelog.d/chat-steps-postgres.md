## Chat steps stay in Postgres during an outage (2026-12-31)

**Chat** · Kazma starts read-only if Postgres stops answering while it opens saved chat steps.

When Postgres answers again, Kazma requests a normal restart so chats can resume from their saved steps.
