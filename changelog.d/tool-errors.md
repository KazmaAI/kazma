## Failed skill calls appear as failures in chat (2026-12-26)

**Chat** · Kazma now marks web, date conversion, code and vault tool errors as failures.

Kazma can continue after a formatting error, a pytest collection error or a
failed vault write. Vault errors omit the secret value.
Lint findings and failed assertions still appear as reports.
