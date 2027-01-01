## An update removes the packages only the older Kazma needed (2026-12-31)

**Install** · On git and source installs with uv, `kazma update` removes packages that only the older version used and names them, so they cause no more security notices.

The first update only records what is installed. A package stays when another installed package needs it, or when you added it or changed its version yourself.
