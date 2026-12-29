## Chat checks the whole command before a deletion or approval (2026-12-28)

**Chat** · Send deletion and approval commands on their own.

Kazma checks for extra words and question marks after `/kb delete <id>`, `/replay clear` and a typed approval for a named card. The same rule applies to `/unrestricted on` and `/long yolo on`. A pasted task can start on the next line after `/unrestricted` or `/long yolo`.
