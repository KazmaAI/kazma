## Embedding keys follow the server address (2026-12-26)

**Memory** · Embedding requests and memory health use the same key selection rule.

For a configured server, Kazma checks the variable named in `memory.embedding.api_key_env` first, then `KAZMA_EMBED_API_KEY`, then the key for the OpenAI, NVIDIA or Voyage address. When fleet mode selects a server automatically, it prefers the server's own key over `KAZMA_EMBED_API_KEY`. If a configured server has no key, memory health and the log name the variables to set.

With `openai` or `voyage` chosen, the address in the shipped example gives way to that provider's own, unless the model is one NVIDIA hosts.
