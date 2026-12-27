## Tests with a browser, Temporal and the neural OCR run daily, and so does the Docker image (2026-12-27)

**Developer** · The 59 tests that skipped in every CI run now run once a day, and the main Docker image is built and started once a day.

- They skip without Chromium (41), the neural OCR's models (10), Temporal (5), the sandbox's container (2) or bandit (1). Their files' other cases run with them. A day on which any case does not run is red.
- The image starts without any key. Its health address must answer within ten minutes, and it may lack only the model its owner sets up.
- A coverage night that is cut off, or whose upload fails, opens an issue, as a red day does. Coverage now measures the guard (`scripts/service`) too.
