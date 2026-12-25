## The terminal app saves its preferences whole (2026-12-25)

**Chat** · A second terminal started while the first one saved no longer loses your theme and language.

The terminal app wrote `preferences.json` in place, so the file was empty for a
moment during every save. Another terminal that started in that moment took it
for unreadable, began from the defaults and saved them over your choices. Both
writers of the file, the settings and the tour, now write a new file beside it
and rename it into place: a reader finds the old preferences or the new ones.
