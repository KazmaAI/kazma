## Update Kazma's packages without getting in its own way (2026-12-20)

**Install** · `kazma update` on Windows can replace every package, also the ones it needs to read its settings.

The updater loaded yaml and the database driver to learn which parts are installed, and Windows then refused to delete those files. An update that raised one of them stopped half way and left Kazma stopped. A deploy now repairs the packages itself before it gives up, with the tested versions, and an empty package record left by a broken-off install is removed.
