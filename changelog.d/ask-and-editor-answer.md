## An editor or terminal gets Kazma's answer, or the reason there is none (2026-12-25)

**Developer** · `kazma ask` and editors now show the whole answer, also after a "no" or when the model tried again.

What was shown while the model wrote was taken for the answer: a second try's answer, the rest of one that broke off and
Kazma's own lines ("Not done: ...", the files written) were missing. A failed turn now ends with exit code 1. `--model`
holds for that run only; it changed the model of every chat. A closed editor counts as "no" at once.
