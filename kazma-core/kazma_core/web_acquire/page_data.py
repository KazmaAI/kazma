"""Static, bounded page data for thin HTML. Loaded directly by the parser child."""
from __future__ import annotations

import json
from html.parser import HTMLParser


_JS_SHELL_MARKERS = (
    "id=\"root\"",
    "id='root'",
    "id=\"app\"",
    "id='app'",
    "id=\"__next\"",
    "__next_data__",
    "ng-version",
    "data-reactroot",
    "window.__initial_state__",
    "noscript",
)

_SHELL_TEXT_MAX = 2000


def _looks_like_js_shell(html: str) -> bool:
    sample = html[:12000].lower()
    # Require JS app markers AND little article-like content
    if not any(m in sample for m in _JS_SHELL_MARKERS):
        return False
    # Plain sites with a root div + real paragraphs are not shells
    if sample.count("<p") >= 2 or "<article" in sample:
        return False
    return True


def _is_thin_extraction(text: str, html: str) -> bool:
    """Whether Playwright is worth trying.

    A static page may be short. Its markup, including images and inline
    styles, says nothing about the amount a reader can see.
    """
    if not text or not text.strip():
        return True
    # SPA documentation sites (Docusaurus, Next.js docs, GitBook) whose static HTML
    # extract yields under 2000 chars of mostly nav chrome
    html_sample = html[:8000].lower()
    is_spa_doc = any(
        m in html_sample
        for m in ("docusaurus", "next-route-announcer", "__next", "_next/static", "gatsby", "gitbook", "mkdocs")
    )
    if is_spa_doc and len(text) < _SHELL_TEXT_MAX and text.count("\n") < 25:
        return True
    # A shell's static extract is its chrome, a few hundred characters. A
    # longer one is the page: every Wikipedia article (a <noscript> in its
    # head, no <p> in its first 12 KB) was "thin" with 360,000 characters
    # read, and research showed its sources as "quality thin" (2026-10-31).
    if _looks_like_js_shell(html) and len(text.strip()) < _SHELL_TEXT_MAX:
        return True
    return False


def join_lines(*parts):
    return "\n".join(dict.fromkeys(line.strip() for part in parts for line in part.splitlines() if line.strip()))


class _Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.blocks = {"JSON-LD": [], "__NEXT_DATA__": []}
        self.meta = {}
        self.source = ""

    def handle_starttag(self, tag, attrs):
        if tag not in ("script", "meta"):
            return
        fields = {k: v or "" for k, v in attrs}
        if tag == "meta":
            key = (fields.get("property") or fields.get("name", "")).lower()
            if key.startswith(("og:", "product:")):
                self.meta[key] = fields.get("content", "")
        elif fields.get("type", "").partition(";")[0].strip().lower() == "application/ld+json":
            self.source = "JSON-LD"
        elif fields.get("id") == "__NEXT_DATA__":
            self.source = "__NEXT_DATA__"

    def handle_endtag(self, tag):
        if tag == "script":
            self.source = ""

    def handle_data(self, data):
        if self.source:
            self.blocks[self.source].append(data)


def _invalid_constant(value):
    raise ValueError("Not a JSON number")


def _decode(raw):
    # Bound nesting before handing the string to Python's recursive decoder.
    depth = 0
    quoted = escaped = False
    for char in raw:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char in "[{":
            depth += 1
            if depth > 48:
                return None
        elif not quoted and char in "]}":
            depth -= 1
            if depth < 0:
                return None
    try:
        return json.loads(raw, parse_float=str, parse_int=str, parse_constant=_invalid_constant)
    except ValueError:
        return None


def _field(obj, *keys):
    for key in keys:
        value = obj.get(key)
        if isinstance(value, dict):
            value = value.get("name") or value.get("addressLocality")
        if isinstance(value, str) and value:
            return " ".join(value[:500].encode("utf8", "replace").decode().split())
    return ""


def _line(obj):
    if isinstance(obj.get("item"), dict):
        obj = obj["item"]
    offer = obj.get("offers")
    if isinstance(offer, list) and offer:
        offer = offer[0]
    if not isinstance(offer, dict):
        offer = obj
    price = _field(offer, "price", "lowPrice", "amount", "product:price:amount", "og:price:amount")
    currency = _field(offer, "priceCurrency", "currency", "product:price:currency", "og:price:currency")
    fields = [
        _field(obj, "name", "title", "headline", "og:title"),
        f"{price} {currency}".strip() if price else "",
        _field(offer, "availability", "product:availability").removeprefix("https://schema.org/"),
        _field(obj, "location", "address", "city", "place"),
        _field(obj, "datePublished", "date", "createdAt", "validFrom"),
        _field(offer, "seller") or _field(obj, "seller"),
        _field(obj, "url", "item", "og:url") or _field(offer, "url"),
    ]
    return " | ".join(filter(None, fields))


def _rows(root, next_data):
    stack = [(root, "")]
    while stack:
        node, total = stack.pop()
        if isinstance(node, list):
            count = total or str(len(node))
            stack.extend((item, count) for item in reversed(node) if isinstance(item, (dict, list)))
        elif isinstance(node, dict):
            items = node.get("itemListElement")
            if isinstance(items, list):
                stack.append((items, _field(node, "numberOfItems")))
            elif next_data and not (total and _field(node, "title", "name", "headline")):
                count = _field(node, "total", "totalCount", "numberOfItems")
                stack.extend((v, count) for v in reversed(node.values()) if isinstance(v, (dict, list)))
            else:
                line = _line(node)
                if line:
                    yield total, line
                for key in ("mainEntity", "@graph"):
                    if key in node:
                        stack.append((node[key], ""))


def extract_page_data(html):
    tags = _Tags()
    try:
        tags.feed(html)
        tags.close()
    except (ValueError, AssertionError):
        pass  # Keep complete blocks preceding malformed markup.
    meta = _line(tags.meta)
    remaining = 2 * 1024**2
    lines = []
    seen = set()
    for source in ("JSON-LD", "meta tags", "__NEXT_DATA__"):
        if source == "meta tags":
            if meta and meta not in seen:
                lines.extend(["From the page's own data (meta tags)", meta])
            continue
        heading = True
        for raw in tags.blocks[source]:
            if len(raw) > remaining:
                continue
            size = len(raw.encode("utf8"))
            if size > remaining:
                continue
            remaining -= size
            for total, line in _rows(_decode(raw), source == "__NEXT_DATA__"):
                if line in seen:
                    continue
                if heading:
                    lines.append(f"From the page's own data ({source})")
                    heading = False
                if total and f"Total: {total}" not in lines:
                    lines.append(f"Total: {total}")
                lines.append(line)
                seen.add(line)
                if len(seen) == 60:
                    return "\n".join(lines)[:16_000]
    return "\n".join(lines)[:16_000]
