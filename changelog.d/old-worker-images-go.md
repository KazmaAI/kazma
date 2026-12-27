## Old document worker images don't pile up (2026-12-28)

**Install** · A new document worker image removes every older one that nothing uses.

Kazma used to keep the newest older image as well. The images that Kazma's own supervisor serves or asks for stay, and so does one that a running document job uses. Where no supervisor of this install runs, the newest older image stays too, because another install may use it.
