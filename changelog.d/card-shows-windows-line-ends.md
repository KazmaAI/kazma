## Approval cards say when a file has Windows line ends (2027-01-01)

**Chat apps** · An approval card for a file says "Windows line ends (CR LF)" when every line ends that way.

In Telegram, Discord, Slack and WhatsApp, a file or a change that has both kinds of line ends shows each CR as `⟨U+000D⟩`. A CR after a `\` is always shown, because a shell reads it as a character.
