## A finished crawl stays finished when another one starts (2026-12-27)

**Research** · A crawl that ended at the moment another crawl started could be listed as interrupted, with its pages lost from the count.

Starting or resuming a crawl reads the whole list first. A crawl that ended just after that was written back from the old copy: "interrupted", with fewer pages. Now each crawl that such a change touches has to be as it was read; if it moved meanwhile, the list is read again, in up to eight attempts. The settings store can check several revisions in one write for this, with SQLite and with Postgres.
