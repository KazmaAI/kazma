## Browser tests no longer give Windows wrong sign-in tries (2026-12-25)

**Developer** · Tests start the installed Microsoft Edge with a profile that never asks Windows about the password.

A new, empty Edge profile asks Windows whether the account's password is empty. Windows counts that as a wrong sign-in try, and ten in ten minutes lock the account. Three tests did so on every run. A check now refuses any other way for a test or a script to start an installed Edge or Chrome. An installed Edge that does not start fails the test; before, the test was skipped.
