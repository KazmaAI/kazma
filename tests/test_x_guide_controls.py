from __future__ import annotations

from pathlib import Path

from kazma_ui.i18n import t


def test_guides():
    guide = Path(__file__).resolve().parents[1] / "docs/docs/guide"
    for page in guide.glob("x-*.md"):
        text = page.read_text("utf8")
        for lang in ("en","ar"):
            assert t("settings.xt.editor_title",lang) in text
            assert t("settings.xt.editor_all",lang) in text
    text = (guide / "x-auto-reply.md").read_text("utf8")
    for term in ("quarter", "ربع", "15,000", "١٥٬٠٠٠", "short, standard or full", "/x retry <summon_id> <revision>"):
        assert term in text
