## Each model uses its provider's key (2026-12-26)

**Chat** · Kazma uses the provider's saved key first, then its own environment variable.

When updating, set `KAZMA_MODEL` to keep your previous model if `KAZMA_PROVIDER` and a key variable would select the provider's default.
