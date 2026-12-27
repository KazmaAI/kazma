## Old document worker images don't pile up (2026-12-28)

**Install** · A new document worker image removes every older one that nothing uses.

Kazma used to keep the newest older image as well, up to 2.3 GB. The image that Kazma still runs stays until the next build. `prune --keep N` leaves the N newest.
