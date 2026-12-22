from __future__ import annotations

import pymupdf as fitz
import pytest
from kazma_core.documents.mutation_worker import WorkerError, _optimize, _verify_print


@pytest.mark.parametrize("detail", ["stroke", "stamp", "vowel", "corner"])
def test_small_ink(detail):
    with fitz.open() as source, fitz.open() as copy:
        page = source.new_page()
        box = fitz.Rect(4, 4, 26, 26)
        if detail == "stroke":
            page.draw_line((5, 10), (25, 10), width=.25)
        elif detail == "stamp":
            page.draw_circle((14, 14), 7, width=.6, color=(.9, .9, .9))
        elif detail == "corner":
            pix = fitz.Pixmap(fitz.csRGB, 4, 4, bytes([130, 130, 130])*16, False)
            page.insert_image(fitz.Rect(5, 5, 6, 6), pixmap=pix)
        else:
            page.insert_htmlbox(fitz.Rect(4, 4, 140, 60), "دُ", css="* {font-size: 9pt}")
            glyph = next(c for b in page.get_text("rawdict")["blocks"] for line in b["lines"]
                         for span in line["spans"] for c in span["chars"] if c["c"] == "ُ")
            box = fitz.Rect(glyph["bbox"])
            box.x0 -= 2
            box.x1 += 2
            box.y1 = glyph["origin"][1] - 2
        copy.insert_pdf(source)
        _verify_print(source, copy, 0)
        copy[0].draw_rect(box, fill=(1, 1, 1), color=None)
        assert copy[0].get_text() == source[0].get_text()
        with pytest.raises(WorkerError, match="Rendered"):
            _verify_print(source, copy, 0)


def test_lossy_scan(tmp_path):
    path = tmp_path / "dots.pdf"
    out = tmp_path / "copy.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=432, height=216)
        pix = fitz.Pixmap(fitz.csGRAY, 2400, 1200, bytes([255])*2880000, False)
        for n in range(1, 6):
            pix.set_pixel(300*n, 170*n, (150,))
        page.insert_image(page.rect, pixmap=pix)
        doc.save(path)
    with pytest.raises(WorkerError, match="Rendered"):
        _optimize(path, out, 2, 150, 0)


@pytest.mark.parametrize("level", [247, 230, 200])
def test_ink_painted_lighter_than_it_was_is_refused(level):
    with fitz.open() as source, fitz.open() as copy:
        page = source.new_page()
        page.draw_line((5, 10), (25, 10), width=0.25, color=(0, 0, 0))
        copy.insert_pdf(source)
        fill = level / 255
        copy[0].draw_rect(fitz.Rect(4, 8, 28, 14), fill=(fill, fill, fill), color=None)
        with pytest.raises(WorkerError, match="ink disappeared"):
            _verify_print(source, copy, 0)


def test_a_gray_stroke_that_was_already_gray_stays():
    with fitz.open() as source, fitz.open() as copy:
        page = source.new_page()
        page.draw_line((5, 10), (25, 10), width=0.6, color=(230 / 255, 230 / 255, 230 / 255))
        page.draw_rect(fitz.Rect(40, 40, 180, 120), fill=(186 / 255, 186 / 255, 186 / 255), color=None)
        copy.insert_pdf(source)
        _verify_print(source, copy, 0)


def test_a_good_optimized_copy_keeps_pictures_gray_type_and_thin_lines(tmp_path):
    path, out = tmp_path / "page.pdf", tmp_path / "smaller.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=450, height=620)
        blocks = bytearray()
        for y in range(80):
            shade = 40 if y < 40 else 210
            blocks.extend(bytes((shade, 30, 20)) * 120)
        page.insert_image(fitz.Rect(36, 36, 240, 200), pixmap=fitz.Pixmap(fitz.csRGB, 120, 80, bytes(blocks), False))
        gray = fitz.Pixmap(fitz.csGRAY, 80, 60, bytes([186]) * 4800, False)
        page.insert_image(fitz.Rect(260, 36, 400, 160), pixmap=gray)
        page.insert_htmlbox(fitz.Rect(36, 220, 400, 280), "دُ سؤال رفيع", css="* {font-size: 12pt}")
        page.draw_line((36, 320), (300, 320), width=0.25, color=(0, 0, 0))
        doc.save(path)
    _optimize(path, out, 2, 200, 7)
    with fitz.open(path) as before, fitz.open(out) as after:
        assert before[0].get_text() == after[0].get_text()
        assert len(after[0].get_image_info()) == len(before[0].get_image_info()) == 2


@pytest.mark.parametrize("width", [0.25, 0.6])
def test_near_white_ink_is_refused(width):
    with fitz.open() as source, fitz.open() as copy:
        page = source.new_page()
        page.draw_line((5, 10), (25, 10), width=width, color=(0, 0, 0))
        copy.insert_pdf(source)
        copy[0].draw_rect(fitz.Rect(4, 8, 28, 14), fill=(250 / 255, 250 / 255, 250 / 255), color=None)
        with pytest.raises(WorkerError, match="ink disappeared"):
            _verify_print(source, copy, 0)


def test_a_thin_stroke_covered_with_gray_is_ink_loss():
    with fitz.open() as source, fitz.open() as copy:
        page = source.new_page()
        page.draw_line((5, 10), (25, 10), width=0.25, color=(0, 0, 0))
        copy.insert_pdf(source)
        copy[0].draw_rect(fitz.Rect(4, 8, 28, 14), fill=(230 / 255, 230 / 255, 230 / 255), color=None)
        with pytest.raises(WorkerError, match="ink disappeared"):
            _verify_print(source, copy, 0)


def test_reordered_outlines():
    with fitz.open() as first, fitz.open() as second:
        for doc, titles in ((first, ("Alpha", "Beta")), (second, ("Beta", "Alpha"))):
            doc.new_page()
            doc.set_toc([[1, title, 1] for title in titles])
        _verify_print(first, second, 0)
        second.set_toc([[1, "Beta", 1], [1, "Other", 1]])
        with pytest.raises(WorkerError):
            _verify_print(first, second, 0)


def test_reordered_links():
    with fitz.open() as first, fitz.open() as second:
        for doc, order in ((first, (1, 2)), (second, (2, 1))):
            page = doc.new_page()
            for i in order:
                page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(12, 40*i, 60, 40*i+15),
                                  "uri": f"https://example.org/{i}"})
        del page
        assert [len(doc[0].get_links()) for doc in (first, second)] == [2, 2]
        _verify_print(first, second, 0)
        page = second[0]
        link = page.get_links()[0]
        link["from"] += (35, 0, 35, 0)
        page.update_link(link)
        with pytest.raises(WorkerError):
            _verify_print(first, second, 0)


@pytest.mark.parametrize("size", [(1, 1), (3, 2), (5, 5), (61, 40)])
def test_the_fast_neighborhood_is_the_rank_filter(size):
    import random

    from kazma_core.documents.mutation_worker import _darkest_nearby
    from PIL import Image, ImageFilter

    draw = random.Random(7)
    page = Image.new("L", size)
    page.putdata([draw.randrange(256) for _ in range(size[0] * size[1])])
    want = page.copy()
    if min(size) >= 5:
        want = page.filter(ImageFilter.MinFilter(5))
    else:
        width, height = size
        want.putdata([min(page.getpixel((x, y)) for x in range(max(0, a - 2), min(width, a + 3))
                          for y in range(max(0, b - 2), min(height, b + 3)))
                      for b in range(height) for a in range(width)])
    assert _darkest_nearby(page).tobytes() == want.tobytes()
