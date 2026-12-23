from __future__ import annotations

import random

import pymupdf as fitz
import pytest
from kazma_core.documents.service import DocumentService

from tests.test_document_generation_phase7 import _config


def worksheet(path, pages=2, pictures=None):
    """*pages* questions, the first *pictures* of them (all of them by
    default) with a picture: the pictures are nearly all of the work."""
    with fitz.open() as doc:
        for index in range(pages):
            page = doc.new_page(width=450, height=620)
            page.insert_text((20, 30), f"Question {index+1}")
            page.insert_htmlbox(fitz.Rect(20, 40, 420, 90), "سؤال")
            if pictures is not None and index >= pictures:
                continue
            pix = fitz.Pixmap(fitz.csRGB, 800, 600, random.Random(index).randbytes(800*600*3), False)
            page.insert_image(fitz.Rect(10, 100, 200, 245), pixmap=pix)
        doc.save(path)


async def test_print_pdf_round_trip(tmp_path):
    source = tmp_path / "exam.pdf"
    worksheet(source)
    result = await DocumentService(config=_config(tmp_path, max_pages=3)).pdf_optimize(
        source, approved_path=source, tenant_id="tenant", workspace_id="workspace", actor_id="actor",
        export_dir=tmp_path / "exports")
    assert result.ok, result.message
    output = result.data.export_path
    assert output.stat().st_size < source.stat().st_size
    with fitz.open(source) as before, fitz.open(output) as after:
        assert len(after) == len(before) == 2
        for p, q in zip(before, after, strict=True):
            assert p.get_text() == q.get_text() and p.get_text().strip()
            assert len(q.get_image_info()) == 1
            assert q.get_image_info()[0]["bbox"][0] > 17
            assert all(row[1] != "n/a" for row in q.get_fonts())


@pytest.mark.parametrize("loss", ["page", "text", "image", "render"])
def test_verification_rejects_damage(tmp_path, loss):
    from kazma_core.documents.mutation_worker import WorkerError, _embed_print_fonts, _verify_print

    source = tmp_path / "exam.pdf"
    worksheet(source)
    with fitz.open(source) as before, fitz.open(source) as damaged:
        with pytest.raises(WorkerError, match="not embedded"):
            _verify_print(before, damaged, 0)
        _embed_print_fonts(damaged)
        _verify_print(before, damaged, 0)
        if loss == "page":
            damaged.delete_page(1)
        elif loss == "text":
            damaged[0].insert_text((25, 50), "changed")
            _embed_print_fonts(damaged)
        elif loss == "image":
            damaged[0].delete_image(damaged[0].get_images()[0][0])
        else:
            damaged[0].draw_rect(fitz.Rect(30, 100, 180, 220), fill=(0, 0, 0))
        with pytest.raises(WorkerError):
            _verify_print(before, damaged, 0)


def test_reader_view_and_navigation(tmp_path):
    from kazma_core.documents.mutation_worker import _optimize

    path, output = tmp_path / "mixed.pdf", tmp_path / "smaller.pdf"
    with fitz.open() as doc:
        for index, rotation in enumerate((0, 90, 180, 270)):
            p = doc.new_page()
            p.set_mediabox(fitz.Rect(30, 40, 580, 780))
            p.set_cropbox(fitz.Rect(54, 35, 522, 680))
            p.insert_htmlbox(fitz.Rect(20, 20, 350, 70), "سؤال")
            p.insert_text((45, 230), "Searchable scan", render_mode=3)
            pix = fitz.Pixmap(fitz.csRGB, 800, 600, random.Random(index).randbytes(800*600*3), False)
            p.insert_image(fitz.Rect(20, 110, 220, 260), pixmap=pix)
            alpha = fitz.Pixmap(fitz.csRGB, 60, 60, bytes([0, 128, 0, 128]) * 3600, True)
            p.insert_image(fitz.Rect(300, 400, 375, 475), pixmap=alpha)
            p.draw_rect(fitz.Rect(3, 3, 15, 15), fill=(1, 0, 0), color=None)
            p.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(20, 20, 150, 55),
                           "uri": "https://example.invalid/"})
            p.set_rotation(rotation)
        doc[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(80, 310, 150, 340),
                            "page": 2, "to": fitz.Point(110, 130)})
        doc.set_metadata({"title": "Exam"})
        doc.set_page_labels([{"startpage": 0, "prefix": "Q", "style": "D", "firstpagenum": 1}])
        doc.set_toc([[1, "Exam", 1], [2, "Answers", 3]])
        doc.save(path)

    _optimize(path, output, 4, 200, 7)
    with fitz.open(path) as before, fitz.open(output) as after:
        assert after.metadata["title"] == "Exam"
        assert before.get_toc() == after.get_toc()
        assert before.get_page_labels() == after.get_page_labels()
        margin = 7 * 72 / 25.4
        for i, (source, result) in enumerate(zip(before, after, strict=True)):
            assert "Searchable scan" in result.get_text()
            assert source.rect == result.rect
            w, h = source.rect.width, source.rect.height
            k = 1 - margin * 2 / min(w, h)
            mapping = fitz.Matrix(k, 0, 0, k, w * (1-k)/2, h * (1-k)/2)
            links = result.get_links()
            assert links[0]["uri"] == "https://example.invalid/"
            assert list(links[0]["from"]) == pytest.approx(list(source.get_links()[0]["from"] * mapping), abs=.05)
            if i == 0:
                assert links[1]["page"] == 2
                assert list(links[1]["to"]) == pytest.approx(list(source.get_links()[1]["to"] * mapping), abs=.05)
                old = before.get_toc(False)[1][3]["to"]
                assert list(after.get_toc(False)[1][3]["to"]) == pytest.approx(list(old * mapping), abs=.05)
            expected = fitz.Point(9, 9) * source.rotation_matrix * mapping
            assert result.get_pixmap().pixel(round(expected.x), round(expected.y)) == (255, 0, 0)


@pytest.mark.parametrize("damage", ["mark", "clip", "reverse", "swap"])
def test_small_local_losses_are_refused(damage):
    from kazma_core.documents.mutation_worker import WorkerError, _verify_print

    with fitz.open() as before, fitz.open() as after:
        for i in range(2):
            p = before.new_page(width=600, height=600)
            p.draw_rect(fitz.Rect(5 + i*20, 5, 8 + i*20, 8), fill=(0, 0, 0), color=None)
            pix = fitz.Pixmap(fitz.csRGB, 50, 50, bytes([220, 0, 0])*2500, False)
            p.insert_image(fitz.Rect(80, 70, 140, 130), pixmap=pix)
        after.insert_pdf(before)
        _verify_print(before, after, 0)
        if damage == "mark":
            after[0].draw_rect(fitz.Rect(4, 4, 10, 10), fill=(1, 1, 1), color=None)
        elif damage == "clip":
            after[0].draw_rect(fitz.Rect(80, 70, 84, 130), fill=(1, 1, 1), color=None)
        elif damage == "reverse":
            after[0].set_rotation(180)
        else:
            after.select([1, 0])
        with pytest.raises(WorkerError, match="Rendered"):
            _verify_print(before, after, 0)


def test_tiny_original_is_not_replaced(tmp_path):
    from kazma_core.documents.mutation_worker import WorkerError, _optimize

    path = tmp_path / "tiny.pdf"
    with fitz.open() as doc:
        doc.new_page()
        doc.save(path)
    original = path.read_bytes()
    with pytest.raises(WorkerError, match="did not shrink"):
        _optimize(path, tmp_path / "result.pdf", 1, 200, 7)
    assert path.read_bytes() == original
