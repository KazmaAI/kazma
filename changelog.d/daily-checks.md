## Tests with a real browser, Temporal and the neural OCR run daily, and so does the Docker image (2026-12-27)

**Developer** · The 59 tests that no CI job ran now run once a day, and the main Docker image is built and started once a day.

- The tests need a real Chromium, Temporal, the sandbox's container, the neural OCR's models or bandit. A day on which one of them, or one case of it, skips is red.
- The image starts without any key. Its health address must answer within ten minutes, and it may lack only the model its owner sets up.
- A coverage night that is cut off opens an issue, as a red day does. Coverage now measures the guard (`scripts/service`) too.
