## One start-up check for every launcher (2026-12-27)

**Security** · Kazma will not start if `KAZMA_SECRET` contains an example value.

Set at least 32 random characters in the installation's `.env` and update any environment override. For local startup, remove the line and unset the variable to let Kazma generate a secret. The security report uses the same check.
