## Chat approval cards show the call exactly as it is (2026-12-25)

**Chat apps** · An approval card on Discord, Telegram, Slack or WhatsApp shows the tool, its arguments and the reason as they are written.

A call's own words could hide a part of the card on Discord (`||...||`), pose as a Kazma link, or lose the marks of a tool's name such as `mcp__notes__read`. The arguments and stored drafts are now in a block no app reads marks in, the rest is escaped, and an invisible character in a tool's name or in the reason is shown as a mark. The card a resumed turn asks with, the answered card, a question, and the notice that an approval expired follow the same rule. A swarm worker's name, task and output no longer make links on Slack or Discord.
