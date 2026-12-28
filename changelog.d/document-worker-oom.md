## Out of memory is said when Docker is slow, too (2026-12-28)

**Documents** · When a document needs more memory than its worker may use, Kazma says so also when Docker notes the reason a moment late.

Before, the message was sometimes "Document parser produced no result". Kazma now asks Docker again for up to two seconds when a worker was ended from outside.
