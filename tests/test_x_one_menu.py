"""X Agent navigation and disclosure contracts."""
from __future__ import annotations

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
