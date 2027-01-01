## A Word file with its own fonts is always read (2027-01-01)

**Documents** · A Word file that carries its fonts is read whatever bytes a font begins with.

Word stores an embedded font with its first bytes mixed with a random key. A file is refused for an archive inside it only when the part really begins like an archive.
