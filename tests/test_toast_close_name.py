from __future__ import annotations

from pathlib import Path


def test_the_notice_close_button_is_named() -> None:
    from kazma_ui.i18n import t

    text = (Path(__file__).parents[1] / "kazma-ui/kazma_ui/templates/components/toast.html").read_text(encoding="utf-8")
    line = next(row for row in text.splitlines() if "toast-dismiss" in row)
    svg = text.split("toast-dismiss", 1)[1].split("</button>", 1)[0]
    assert 'type="button"' in line and "aria-label=\"{{ t('common.close') }}\"" in line
    assert 'aria-hidden="true"' in svg
    assert (t("common.close", "en"), t("common.close", "ar")) == ("Close", "إغلاق")
