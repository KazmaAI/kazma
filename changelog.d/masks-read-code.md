## Approval cards use Python’s reading of quoted text (2027-01-01)

**Security** · Kazma checks where a hidden word appears before offering Approve.

Python identifies strings, comments and expressions inside formatted strings.
Cards that hide a program name in a package command or a call in a file edit
offer Deny only. Three-digit numbers in Python code stay visible.
