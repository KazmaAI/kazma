## Three library updates, one library fewer (2026-12-27)

**Install** · Uvicorn moves to 0.58, and the E2B extra no longer installs `wcmatch`, which had a known advisory.

The newest E2B client works without `wcmatch`, so Kazma asks for that client instead of a repaired `wcmatch`. The tool that writes a release's list of parts moves to CycloneDX 9.
