"""X Agent navigation and disclosure contracts."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui"
TEMPLATES = ROOT / "templates"


def editor():
    return (TEMPLATES / "partials/x_settings.html").read_text("utf8")


def test_settings_live_in_the_agent():
    assert 'id="xs-panel-settings"' in (TEMPLATES / "x_studio.html").read_text("utf8")
    assert 'class="xr-menu"' not in editor()
    assert 'id="xr-mode"' not in (TEMPLATES / "settings.html").read_text("utf8")

def test_every_disclosure_has_a_summary():
    assert 'class="xr-group"' in editor()
    for group in editor().split('class="xr-group"')[1:]:
        assert '<summary' in group.split('</details>', 1)[0]

def test_review_is_one_choice():
    assert 'id="xr-review"' in editor() and 'xReviewChoice(' in editor()
    assert 'xDuration(' in editor()

def test_post_word():
    for name in ("x_studio", "x_dataset"):
        assert "تغريد" not in (ROOT / f"i18n/catalog/{name}.py").read_text("utf8")
    catalog = (ROOT / "i18n/catalog/x_dataset.py").read_text("utf8")
    assert "01 ·" not in catalog and "02 ·" not in catalog and "03 ·" not in catalog
    assert "credentials above" not in (ROOT / "i18n/catalog/settings.py").read_text("utf8")

def test_file_controls_have_localized_labels():
    assert "x-file-picker" in editor()
    assert "x-file-picker" in (TEMPLATES / "x_studio.html").read_text("utf8")

def _checks_sharing_a_key(markup):
    """A reply on two subjects has every check twice: a list keyed by the check's name breaks."""
    return re.findall(r'x-for="[^"]*checks[^"]*"\s+:key="[^"]*\.check"', markup)

def test_repeated_checks_each_have_a_place():
    assert _checks_sharing_a_key('<template x-for="check in (c.checks || [])" :key="check.check">')
    for page in TEMPLATES.rglob("*.html"):
        assert not _checks_sharing_a_key(page.read_text("utf8")), page.name

def test_arabic_words_use_the_digits_of_the_pages():
    """KazmaFormat writes 1, 2, 3 in both languages, so a label beside it does too."""
    from kazma_core.x_api.governance import REASONS
    from kazma_ui.i18n import TRANSLATIONS

    other = re.compile("[\u0660-\u0669]")
    assert other.search("\u0663\u0660")
    words = {key: text["ar"] for key, text in TRANSLATIONS.items()} | {key: str(text) for key, text in REASONS.items()}
    assert not [key for key, text in words.items() if other.search(text)]

def test_working_day_fixture():
    from tests._x_workday import workday

    data = workday("en")
    assert len(data["subjects"]) == 5
    assert data["readiness"]["next"] and data["readiness"]["mode"] == "auto"
