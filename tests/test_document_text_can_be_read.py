"""Text in a made document stands out from what lies behind it (WCAG contrast 4.5 to 1)."""

from __future__ import annotations

from pathlib import Path

import pytest

BODY = "# First\n\nWords.\n\n## Second\n\nWords.\n\n### Third\n\nWords.\n\n| Month | Total |\n|---|---|\n| Jan | 1 |"


def _contrast(one: tuple[int, int, int], other: tuple[int, int, int]) -> float:
    def light(rgb: tuple[int, int, int]) -> float:
        parts = [c / 255 / 12.92 if c / 255 <= 0.04045 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _rgb(value: str) -> tuple[int, int, int]:
    return tuple(int(value[-6:][i:i + 2], 16) for i in (0, 2, 4))


def test_the_measure_itself() -> None:
    assert _contrast((0, 0, 0), (255, 255, 255)) == pytest.approx(21)
    assert _contrast(_rgb("16223A"), _rgb("16223A")) == 1  # what a header row was


@pytest.mark.parametrize("lang,rows", [
    ("en", [["Month", "Total"], ["Jan", 1], ["Feb", 2], ["Mar", 3]]),
    ("ar", [["الشهر", "المجموع"], ["يناير", 1], ["فبراير", 2], ["مارس", 3]]),
])
def test_every_cell_of_a_sheet_can_be_read(tmp_path: Path, lang: str, rows: list) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from kazma_core.documents.renderer_worker import _generate_xlsx

    _generate_xlsx(tmp_path / "a.xlsx", {"title": "Sales", "lang": lang, "sheets": [{"name": "S", "rows": rows}]})
    sheet = openpyxl.load_workbook(tmp_path / "a.xlsx").worksheets[0]
    cells = [c for row in sheet.iter_rows() for c in row if c.value is not None]
    assert len(cells) == 1 + sum(map(len, rows))
    for cell in cells:
        ground = _rgb(cell.fill.fgColor.rgb) if cell.fill.fill_type else (255, 255, 255)
        assert _contrast(_rgb(cell.font.color.rgb), ground) >= 4.5, cell.coordinate


@pytest.mark.parametrize("lang,title", [("en", "Report"), ("ar", "تقرير")])
def test_every_word_of_a_pdf_can_be_read(tmp_path: Path, monkeypatch, lang: str, title: str) -> None:
    fitz = pytest.importorskip("pymupdf")
    from kazma_core.documents import binaries
    from kazma_core.documents.renderer_worker import _generate_pdf

    monkeypatch.setattr(binaries, "find_soffice", lambda *a, **k: None)  # Kazma's own way, in both languages
    _generate_pdf(tmp_path / "a.pdf", {"title": title, "lang": lang, "sections": [{"heading": title, "body": BODY}]}, [])
    seen = ""
    with fitz.open(tmp_path / "a.pdf") as pdf:
        for page in pdf:
            picture = page.get_pixmap()
            for block in page.get_text("dict")["blocks"]:
                for span in (s for line in block.get("lines", ()) for s in line["spans"] if s["text"].strip()):
                    x, y = int(span["bbox"][0]) - 1, int((span["bbox"][1] + span["bbox"][3]) / 2)
                    colour = f"{span['color']:06x}"
                    assert _contrast(_rgb(colour), picture.pixel(x, y)[:3]) >= 4.5, span["text"]
                    seen += span["text"]
    assert all(word in seen for word in ("First", "Second", "Third", "Month"))
