## A site that refuses Kazma is asked once (2026-12-28)

**Research** · After a refusal (HTTP 403) Kazma tries its own browser at once and doesn't repeat the plain request.

When the browser is refused too, Kazma remembers the page for 30 minutes. After two refused pages it leaves the whole site alone for that time and goes on with other sources. Each space remembers for itself. A hosted reader that you allowed still gets its try. A site that asks Kazma to wait is named, with the seconds that are left.
