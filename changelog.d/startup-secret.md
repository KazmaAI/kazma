## Local sign-in uses the installation's saved secret (2026-12-27)

**Security** · On the first local start, sign in with the KAZMA_SECRET that Kazma saved in the installation's .env file.

`kazma serve` and `serve.py` ask for a KAZMA_SECRET of your own before they listen on any address other than this
computer's. A secret, set or generated, takes priority over KAZMA_AUTH_DISABLED, and the security report says so.
