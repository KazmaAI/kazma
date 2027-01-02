"""Conservative document signals; do not infer failure from extracted prose."""

from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser


_LOGIN_TITLE = re.compile(
    r"(?:log\s?in|sign\s?in|تسجيل\s+(?:الدخول|دخول))"
    r"(?:\s*[|:—–-]\s*[^<>]{1,100})?", re.IGNORECASE)


_TITLE_SCAN, TITLE_MAX = 200_000, 300


class _PageTitle(HTMLParser):
    """A page's own title stands before its body; a drawing in the body can have a <title> too."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = self.shared = ""
        self.reading: list[str] | None = None
        self.over = False

    def handle_starttag(self, tag, attrs):
        self.over = self.over or tag in ("body", "svg")
        if self.over:
            return
        if tag == "title":
            self.reading = []
        elif tag == "meta" and not self.shared:
            fields = dict(attrs)
            if (fields.get("property") or fields.get("name") or "").strip().lower() == "og:title":
                self.shared = fields.get("content") or ""

    def handle_endtag(self, tag):
        if tag == "title" and self.reading is not None:
            self.title, self.reading = self.title or "".join(self.reading).strip(), None

    def handle_data(self, data):
        if self.reading is not None:
            self.reading.append(data)


def page_title(html: str) -> str:
    """The page's <title>, else its og:title, on one line; "" for a page without one."""
    page = _PageTitle()
    page.feed(html[:_TITLE_SCAN])
    shown = (c for c in page.title or page.shared
             if c.isspace() or c in "\u200c\u200d" or not unicodedata.category(c).startswith("C"))
    return " ".join("".join(shown).split())[:TITLE_MAX]


class LoginRequiredError(ValueError):
    """An observed login document must not be indexed or recovered remotely."""


class _LoginDocument(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.password = False
        self.in_title = False
        self.title: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag == "input" and (dict(attrs).get("type") or "").lower() == "password":
            self.password = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)


def is_login_document(html: str) -> bool:
    """Require BOTH a real password input and an explicit login page title.

    A login link/widget, prose about authentication and escaped code examples
    are insufficient. Unknown/SSO/paywall layouts remain unclassified; this
    signal makes no claim to identify every authentication screen.
    """
    if "password" not in html.lower():
        return False
    document = _LoginDocument()
    document.feed(html)
    title = " ".join("".join(document.title).split())
    return document.password and bool(_LOGIN_TITLE.fullmatch(title))
