## Kazma tells where a model server is by its host (2026-12-31)

**Install** · Only the host in an address decides whether a server is on your computer, on your network or elsewhere.

A LiteLLM proxy on the same computer works without a key of its own at `[::1]`, `[::]` and `127.x.x.x` too. On a rented server, an Ollama (port 11434) or an LM Studio with `lmstudio` in its address still needs no key, but it counts as outside your network. The health check no longer asks for a key for a server on your network.
