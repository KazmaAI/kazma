## Approval cards show every line end as it is (2027-01-01)

**Chat apps** · The preview of a file or a change breaks a line only where the file does.

In Telegram, Discord, Slack and WhatsApp, an approval card for writing or changing a file starts a new line only at a real line end. Every other character that could pass for one, such as U+0085 or U+2028, is written out as `⟨U+0085⟩`, as it is on the web page.
