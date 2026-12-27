## Git changes ask every time (2026-12-27)

**Security** · A Git command that changes the repository requires one-time approval.

YOLO and task or tool grants cannot skip the card. With approvals off, Kazma refuses Git changes through both Git tools and shell commands.
Known Git reads follow the usual tool rules.

`kazma ask --yolo` and `kazma acp --yolo` refuse Git changes because nobody can answer the card.
