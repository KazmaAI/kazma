## Off-site backup sign-ins stay with their server (2026-12-28)

**Security** · Kazma checks the off-site backup server on Save, Test, restore, undo and settings import.

Changing folders on the same server keeps the password. A new server needs its password or S3 secret key.
For a move, Kazma checks the server recorded with each password in the bundle’s vault.
If there is no record, save the password again before exporting. Encrypted backup messages hide sign-ins.
