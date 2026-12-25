## An editor or terminal gets Kazma's answer, or the reason there is none (2026-12-25)

**Developer** · `kazma ask` and editors now show the answer when the model needed a second try, and a refusal as one.

The file was written and the editor showed nothing. `kazma ask` now ends with exit code 1, and `"ok": false`, when the
turn failed. `--model` holds for that run only; it changed the model of every chat. An approval whose editor was closed
counts as "no" at once.
