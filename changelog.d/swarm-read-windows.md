## Swarm workers read whole pages (2026-12-28)

**Research** · A worker sees 16,000 characters of a page or file at a time and goes on exactly where the last read ended.

For a Word, PDF or table file the answer names the tool that reads on. A search shows up to 8,000 characters, also under `/unrestricted`. When a worker holds a lot of text, the oldest pages shrink first, to one line in the end, so it doesn't forget what it read, did and couldn't do.
