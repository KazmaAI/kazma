## A settings restore waits when the saved keys can't be read (2027-01-01)

**Security** · A settings restore, its preview and its undo change nothing while Kazma's vault can't be read, and say so.

A model server on this computer that needs no key comes back from a backup without a question about a key.
A restore knows the name of every setting Kazma ships, also where it runs without its `kazma.yaml`.
