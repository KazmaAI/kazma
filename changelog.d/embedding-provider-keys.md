## Embedding keys follow the server address (2026-12-26)

**Memory** · Embedding requests and memory health use the same key selection rule.

Kazma checks the variable named in `memory.embedding.api_key_env` first, then `KAZMA_EMBED_API_KEY`, then the key for the OpenAI, NVIDIA or Voyage server address. If no key is available, memory health and the log name the variables to set.
