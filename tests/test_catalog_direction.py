"""Check visible prefixes independently of the catalog formatter."""
from __future__ import annotations

import re
import unicodedata

from kazma_ui.i18n import TRANSLATIONS


def _wrong_side(text):
    visible = re.sub(r"<[^>]+>|\]\([^)]*\)|\{[^}]*\}|(?:https?:)?//\S+", "", text)
    left = False
    for i, char in enumerate(visible):
        cls = unicodedata.bidirectional(char)
        if cls == "L":
            j = i
            while j and visible[j - 1] in "./~-@#\\":
                j -= 1
            if visible[max(j - 1, 0):j + 1] == "*.":
                j -= 1
            if j and (visible[j - 1].isdigit() or unicodedata.bidirectional(visible[j - 1]) in ("AL", "R")):
                left = True
            if j < i and not left and "LATIN" in unicodedata.name(char, ""):
                return visible[j:i + 1]
            left = True
        elif cls in ("AL", "R", "B", "AN", "PDI"):
            left = False
        elif cls in ("LRI", "FSI", "RLI"):
            left = True
    return None


def test_catalog_prefixes():
    assert _wrong_side("ملف .env") == ".e"
    assert _wrong_side("الأمر /long") == "/l"
    assert _wrong_side("الملفات (*.py)") == "*.p"
    bad = {key: sign for key, row in TRANSLATIONS.items() if (sign := _wrong_side(row["ar"]))}
    assert not bad, bad


def test_prefixes_in_context():
    from kazma_core.documents.arabic import mark_ltr_names

    for prefix in (".", "/", "~", "-", "@", "#", "\\", "~/", "./", "--", "~/."):
        name = prefix + "abc"
        for before in ("", "جرّب ", "كاظمه (", "ملف <code>", "{name} "):
            fixed = before + "\u200e" + name
            assert mark_ltr_names(before + name) == fixed
            assert mark_ltr_names(fixed) == fixed
    assert mark_ltr_names("ملف .env أو /long") == "ملف \u200e.env أو \u200e/long"
    assert mark_ltr_names("ملف ./étude") == "ملف \u200e./étude"
    assert mark_ltr_names("الملفات (*.py)") == "الملفات (\u200e*.py)"
    for text in ("رابط https://example.org/عربي/path", "رابط https://مثال.com/x", "", "Kazma /long", "test.env", "كاظمهAI-test", "1-5 12:00 2026/12/27.",
                 "بين/كلمتين - هنا.", "وثائق/API", '{path} {name}', '<a href="/x">هنا</a>',
                 "موقع https://example.org/a-b", "رابط [هنا](/x)", "زر //example.org",
                 "جرّب \u2066/long\u2069", "ملف \u200e.env"):
        assert mark_ltr_names(text) == text
