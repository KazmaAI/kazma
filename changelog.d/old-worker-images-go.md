## Old document worker images don't pile up (2026-12-28)

**Install** · A new document worker image removes the older ones that Kazma doesn't use.

Kazma used to keep the newest older image as well. The images that Kazma's own supervisor serves or asks for stay, and so does one that a running document job uses. A deploy removes them only after its checks passed. When that supervisor has been silent for five minutes, the newest older one stays too. If you run a second supervised Kazma by hand on the same Docker engine, build in both with `--no-prune`.
