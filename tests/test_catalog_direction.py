"""Check visible prefixes independently of the catalog formatter."""
from __future__ import annotations

import re
import subprocess
import sys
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
            if j and not (visible[j - 1] == "و" and (j == 1 or visible[j - 2].isspace())) and (
                visible[j - 1].isdigit() or unicodedata.bidirectional(visible[j - 1]) in ("AL", "R")):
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
    assert _wrong_side("و/yolo") == "/y"
    bad = {key: sign for key, row in TRANSLATIONS.items() if (sign := _wrong_side(row["ar"]))}
    assert not bad, bad


def test_prefixes_in_context():
    from kazma_core.arabic.direction import mark_ltr_names

    for prefix in (".", "/", "~", "-", "@", "#", "\\", "~/", "./", "--", "~/."):
        name = prefix + "abc"
        for before in ("", "جرّب ", "كاظمه (", "{name} "):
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


def test_code_and_boundaries():
    from kazma_core.arabic.direction import mark_ltr_names

    for sample in ("<code>/long</code>", "`/help topics`"):
        fixed = "ملف \u200e" + sample
        assert mark_ltr_names("ملف " + sample) == fixed
        assert mark_ltr_names(fixed) == fixed
    for before in ("و", "ملف و", "Latin\n", "Latin\u2069"):
        for name in ("/yolo", ".env"):
            assert mark_ltr_names(before + name) == before + "\u200e" + name
    for value in ("7-Zip", "3.x", "@حسابك", "و/أو", "نحو/API"):
        assert mark_ltr_names(value) == value


def test_catalog_code_is_copyable():
    from kazma_core.arabic.direction import mark_ltr_names

    for key, row in TRANSLATIONS.items():
        assert mark_ltr_names(row["ar"]) == row["ar"], key
    samples = re.compile(r"`([^`]*)`|<code\b[^>]*>(.*?)</code>", re.S | re.I)
    bad = [key for key, row in TRANSLATIONS.items()
           if any("\u200e" in m[0] for m in samples.finditer(row["ar"]))]
    assert not bad, bad


def test_light_catalog_import():
    subprocess.run(
        [sys.executable, "-c", "import sys, kazma_ui.i18n; assert 'kazma_core.documents' not in sys.modules"],
        check=True, timeout=30,
    )
