## `crawl_site` over MCP only reads when nobody can approve (2026-12-30)

**Security** · Without a way to ask you, `crawl_site` in `kazma mcp` gives another app the list of pages it found and saves none of them.

Scheduled read tasks and other agents that call Kazma follow the same rule for `crawl_site`. In the chat, and where Kazma can ask you, a crawl saves its pages.
