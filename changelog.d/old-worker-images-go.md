## Old document worker images don't pile up (2026-12-28)

**Install** · A new document worker image removes the older ones that this install built and nothing uses.

Kazma used to keep the newest older image as well. The images that Kazma's own supervisor serves or asks for stay, and so does one that a running document job uses. One more stays: the newest one that this install didn't build, because another install may use it.
