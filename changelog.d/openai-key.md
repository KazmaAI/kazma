## Kazma sends the OpenAI key only to OpenAI (2026-12-31)

**Security** · A server you set as `llm.base_url` uses a key of its own, and `OPENAI_API_KEY` is for OpenAI's address.

For your own server, set `CUSTOM_API_KEY` or save its key in Settings. When the key is missing, Kazma names the server and the variable. Local servers still work without a key.
