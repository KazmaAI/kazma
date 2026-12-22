## Replace orjson and update the docs site's HTML parser (2026-12-22)

**Security** · Packages that ask for orjson now get meteorjson, which fixes three advisories no orjson release fixes.

An update leaves an older orjson on disk unused. The security report counts it as reviewed only while meteorjson answers its import. The documentation site builds with parse5 8.1.1.
