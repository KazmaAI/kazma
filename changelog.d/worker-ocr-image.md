## A changed scan reader reaches the document worker (2026-12-28)

**Documents** · When the scan reader's installer or its package list changes, the document worker's image gets a new name, so the next build really makes a new one.

This matters when documents are read in containers. The name changes with this update too: after `kazma update`, run `python scripts/document_worker_image.py build` once, as after every update that changes it.
