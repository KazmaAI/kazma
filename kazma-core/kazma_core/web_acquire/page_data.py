"""Static, bounded page data for thin HTML. Loaded directly by the parser child."""
from __future__ import annotations

import json
from html.parser import HTMLParser


_JS_SHELL_MARKERS = ('id="root"', "id='root'", 'id="app"', "id='app'", 'id="__next"',
                     "__next_data__", "ng-version", "data-reactroot", "window.__initial_state__", "noscript")


def _looks_like_js_shell(html):
    sample = html[:12000].lower()
    return sample.count("<p") < 2 and "<article" not in sample and any(m in sample for m in _JS_SHELL_MARKERS)


def _is_thin_extraction(text, html):
    """The reader's shell and short SPA documentation checks."""
    sample = html[:8000].lower()
    spa = ("docusaurus", "next-route-announcer", "__next", "_next/static", "gatsby", "gitbook", "mkdocs")
    return (not text.strip() or len(text.strip()) < 2000 and _looks_like_js_shell(html)
            or len(text) < 2000 and text.count("\n") < 25 and any(m in sample for m in spa))


def join_lines(page, data):
    present = {line.strip() for line in page.splitlines()}
    missing = []
    heading = ""
    for line in data.splitlines():
        if line.startswith("From the page's own data ("):
            heading = line
        elif line not in present:
            if heading and heading not in present:
                missing.append(heading)
            heading = ""
            missing.append(line)
    extra = "\n".join(missing)
    return page + ("\n" if page and extra else "") + extra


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
        return json.loads(raw, strict=False, parse_float=str, parse_int=str, parse_constant=_invalid_constant)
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


def _price(offer):
    spec = offer.get("priceSpecification") or offer.get("price")
    obj = spec if isinstance(spec, dict) else offer
    amount = _field(obj, "price", "lowPrice", "product:price:amount", "og:price:amount")
    if obj is not offer or "currency" in obj:
        amount = amount or _field(obj, "amount")
    high = _field(obj, "highPrice")
    currency = _field(obj, "priceCurrency", "currency") or _field(
        offer, "priceCurrency", "currency", "product:price:currency", "og:price:currency")
    if high and amount:
        amount = f"from {amount} to {high}"
    return f"{amount} {currency}".strip() if amount else ""


def _line(obj):
    """One item as a line, and whether it can stand for the page: a news page's date or a shop's address can't."""
    name = _field(obj, "name", "title", "headline", "og:title")
    if not name:
        return "", False
    offers = obj.get("offers", obj)
    offers = offers if isinstance(offers, list) else [offers]
    prices = ", ".join(filter(None, (_price(o) for o in offers if isinstance(o, dict))))
    place = _field(obj, "location", "address", "city", "place")
    date = _field(obj, "datePublished", "date", "createdAt", "validFrom", "startDate")
    if not (prices or place or date):
        return "", False
    offer = next((o for o in offers if isinstance(o, dict)), obj)
    stock = _field(offer, "availability", "product:availability").rpartition("schema.org/")[2]
    seller = _field(offer, "seller") or _field(obj, "seller")
    url = _field(obj, "url", "item", "og:url") or _field(offer, "url")
    return " | ".join(filter(None, (name, prices, stock, place, date, seller, url))), bool(prices or _field(obj, "startDate"))


def _rows(root, next_data):
    stack = [(root, "")]
    while stack:
        node, total = stack.pop()
        if isinstance(node, list):
            stack.extend((v, total) for v in reversed(node) if isinstance(v, (dict, list)))
        elif isinstance(node, dict):
            if node.get("@type") in ("BreadcrumbList", "WebSite", "Organization", "ImageObject"):
                continue
            line, offer = _line(node)
            if line:
                yield total, line, offer
            count = _field(node, "numberOfItems", "totalResults", "count", "totalCount", "total")
            for key, value in reversed(node.items()):
                if key in ("item", "node"):
                    stack.append((value, total))
                elif key in ("@graph", "mainEntity", "itemListElement") or next_data and (not line or isinstance(value, list)):
                    if isinstance(value, (dict, list)):
                        stack.append((value, count if isinstance(value, list) and count.isdecimal() else ""))


def extract_page_data(html):
    """The page's items as text, and whether they can stand for the page."""
    tags = _Tags()
    try:
        tags.feed(html)
        tags.close()
    except (ValueError, AssertionError):
        pass  # Keep complete blocks preceding malformed markup.
    meta, enough = _line(tags.meta)
    remaining = 2 * 1024**2
    lines = []
    seen = set()
    for source in ("JSON-LD", "meta tags", "__NEXT_DATA__"):
        if source == "meta tags":
            if meta and meta not in seen:
                seen.add(meta)
                lines.extend(["From the page's own data (meta tags)", meta])
            continue
        heading = True
        for raw in tags.blocks[source]:
            size = max(len(raw), len(raw[:remaining].encode("utf8")))
            if size > remaining:
                continue
            remaining -= size
            for total, line, offer in _rows(_decode(raw), source == "__NEXT_DATA__"):
                if len(seen) == 60:
                    return "\n".join(lines)[:16_000], enough
                enough = enough or offer
                if line in seen:
                    continue
                if heading:
                    lines.append(f"From the page's own data ({source})")
                    heading = False
                if total and f"Total: {total}" not in lines:
                    lines.append(f"Total: {total}")
                lines.append(line)
                seen.add(line)
    return "\n".join(lines)[:16_000], enough
