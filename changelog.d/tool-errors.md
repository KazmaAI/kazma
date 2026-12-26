## Tool reports and vault errors in chat (2026-12-26)

**Chat** · Kazma reports web, date conversion, code and vault errors.

Kazma checks for pytest before starting a run and reports import failures.
A run stopped for excessive output or time has uncertain effects.
Vault retrieval distinguishes a missing secret from one the current key cannot open. Vault errors omit secret values.
