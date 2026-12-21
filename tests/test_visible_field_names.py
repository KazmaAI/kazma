"""Human-facing fields use labels. Diagnostic references sit in details."""
from __future__ import annotations

from pathlib import Path

from html.parser import HTMLParser


class _Labels(HTMLParser):
    def __init__(self, names):
        super().__init__()
        self.names = names
        self.details = []
        self.raw = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "details":
            self.details.append("technical-reference" in fields.get("class", "").split())
        if fields.get("x-text") in self.names and not any(self.details):
            self.raw.append(fields["x-text"])

    def handle_endtag(self, tag):
        if tag == "details" and self.details:
            self.details.pop()


def test_control_a_bare_id_in_an_unrelated_fold_is_detected():
    check = _Labels(["p.id"])
    check.feed('<details><span x-text="p.id"></span></details>')
    assert check.raw == ["p.id"]


def test_names_on_the_surveyed_pages():
    templates = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/templates"
    failures = []
    for page, names in {
        "documents": ["p.parser_id", "r.renderer_id", "m.renderer_id"],
        "memory": ["e.id"],
        "knowledge_base": ["lib.id"],
        "settings": ["link.user_id", "t.id", "tenant.id", "adv.id"],
    }.items():
        check = _Labels(names)
        check.feed((templates / (page + ".html")).read_text("utf8"))
        failures.extend((page, name) for name in check.raw)
    assert failures == []
